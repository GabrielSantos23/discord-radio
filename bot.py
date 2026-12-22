import asyncio
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import discord
from discord import app_commands

import letras
from radio import (DIAS, adicionar, avancar, embaralhar, ler_hora, ler_tempo, limpar, linha_em, mover, relogio, remover,
                   restaurar, venceu)

log = logging.getLogger("radio")
PASTA = Path(__file__).parent
CACHE = PASTA / "cache"
YTDLP = str(Path(sys.executable).with_name("yt-dlp"))
FORMATO = "bestaudio[acodec=opus]/bestaudio/best"
MAX_LISTA = 2000
MAX_CACHE = 2 * 1024**3
MAX_BAIXAR = 20 * 60  # mais longa que isso (ou live) toca direto do YouTube, para não demorar a começar
FUSO = ZoneInfo("America/Sao_Paulo")  # o relógio do S20 está em outro fuso

# nome: (filtro do ffmpeg, velocidade)
EFEITOS = {
    "normal": ("", 1),
    "volume nivelado": ("loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000", 1),
    "grave": ("bass=g=8,alimiter=level=false", 1),
    "nightcore": ("aresample=48000,asetrate=60000,aresample=48000", 1.25),
    "lento": ("aresample=48000,asetrate=40800,aresample=48000,aecho=0.8:0.88:60:0.3", 0.85),
    "8d": ("apulsator=hz=0.08", 1),
    "karaokê": ("stereotools=mlev=0.03", 1),
}


def carregar(nome, padrao):
    arquivo = PASTA / nome
    return json.loads(arquivo.read_text("utf-8")) if arquivo.exists() else padrao


# {id do servidor: {"canal", "lista": [{"id", "titulo", "dur", "autor"}], "pos",
#                   e, se mudados: "volume", "efeito", "repetir", "auto", "letra", "chat": canal dos avisos, "painel": [canal, mensagem]}}
radios = carregar("radios.json", {})
# {"playlists": {id do servidor: {nome: lista}}, "tocadas": n, "ultima": título,
#  "paradas": {id do servidor: rádio guardada ao sair da call},
#  "programas": {id do servidor: [{"id", "hora", "dias", "busca", "nome", "canal", "chat"}]}}
extras = {"playlists": {}, "tocadas": 0, "ultima": None, "paradas": {}, "programas": {}} | carregar("extras.json", {})


def salvar():
    for nome, dados in (("radios.json", radios), ("extras.json", extras)):
        tmp = PASTA / (nome + ".tmp")
        tmp.write_text(json.dumps(dados, ensure_ascii=False), "utf-8")
        tmp.replace(PASTA / nome)


@dataclass
class Sessao:
    """O que só vale enquanto o bot está ligado."""
    tarefa: asyncio.Task | None = None
    audio: "Audio | None" = None
    recomecar: float | None = None  # tocar a mesma música de novo a partir deste segundo
    cortado: bool = False
    pausado: bool = False
    anunciando: asyncio.Lock = field(default_factory=asyncio.Lock)
    anunciada: dict | None = None
    voz: asyncio.Lock = field(default_factory=asyncio.Lock)  # conectar e trocar de canal, um de cada vez
    letra: list | None = None  # [(segundo, linha)]; None enquanto procura, [] se não existe
    letra_de: dict | None = None
    letra_credito: str = ""


sessoes = {}
em_segundo_plano = set()


def segundo_plano(coro):
    async def rodar():
        try:
            await coro
        except Exception as e:
            log.warning("em segundo plano: %r", e)

    tarefa = asyncio.create_task(rodar())
    em_segundo_plano.add(tarefa)
    tarefa.add_done_callback(em_segundo_plano.discard)


# ---------- YouTube ----------

async def executar(*args):
    p = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(p.communicate(), 120)
    except BaseException:
        if p.returncode is None:
            p.kill()
        raise
    if p.returncode:
        raise RuntimeError(err.decode(errors="replace").strip()[-500:])
    return out.decode()


def ytdlp(*args):
    # Só YouTube: sem isto, qualquer pessoa no Discord faria o bot abrir endereços da rede de casa.
    return executar(YTDLP, "--use-extractors", "youtube.*", *args)


def link(id_):
    return "https://www.youtube.com/watch?v=" + id_


async def listar(alvo, *opcoes):
    out = await ytdlp("--flat-playlist", *opcoes, "--print", "%(id)s\t%(duration)s\t%(channel)s\t%(title)s", "--", alvo)
    achadas = []
    for linha in out.splitlines():
        id_, dur, autor, titulo = (linha.split("\t", 3) + [""] * 3)[:4]
        if len(id_) == 11 and titulo not in ("[Private video]", "[Deleted video]"):
            achadas.append({"id": id_, "titulo": titulo, "dur": None if dur == "NA" else float(dur),
                            "autor": re.sub(r"( - Topic|VEVO)$", "", autor)})
    return achadas


def buscar(texto, quantas=1):
    alvo = texto if texto.startswith(("http://", "https://")) else f"ytsearch{quantas}:{texto}"
    return listar(alvo, "--no-playlist", "--playlist-items", ":500")


async def baixar(id_):
    for arquivo in CACHE.glob(id_ + ".*"):
        if arquivo.suffix not in (".part", ".ytdl") and ".temp." not in arquivo.name:
            os.utime(arquivo)
            return arquivo
    out = await ytdlp("-f", FORMATO, "--no-mtime", "-o", str(CACHE / "%(id)s.%(acodec)s.%(ext)s"),
                      "--print", "after_move:filepath", "--", link(id_))
    arquivos = sorted((a.stat().st_mtime, a.stat().st_size, a) for a in CACHE.iterdir())
    sobra = sum(tamanho for _, tamanho, _ in arquivos) - MAX_CACHE
    for _, tamanho, arquivo in arquivos:  # as usadas há mais tempo saem primeiro
        if sobra <= 0:
            break
        arquivo.unlink()
        sobra -= tamanho
    return Path(out.strip())


baixando = {}


async def fonte(musica):
    """(arquivo ou endereço, se já é opus)"""
    id_ = musica["id"]
    if not musica.get("dur") or musica["dur"] > MAX_BAIXAR:
        out = await ytdlp("-f", FORMATO, "--print", "%(acodec)s %(url)s", "--", link(id_))
        codec, _, url = out.strip().partition(" ")
        return url, codec == "opus"
    if id_ not in baixando:
        baixando[id_] = asyncio.create_task(baixar(id_))
        baixando[id_].add_done_callback(lambda _: baixando.pop(id_))
    arquivo = await asyncio.shield(baixando[id_])
    return str(arquivo), ".opus." in arquivo.name


class Audio(discord.FFmpegOpusAudio):
    def __init__(self, origem, opus, r, inicio):
        filtro, self.velocidade = EFEITOS[r.get("efeito", "normal")]
        filtros = [filtro] if filtro else []
        volume = r.get("volume", 100)
        if volume != 100:
            filtros.append(f"volume={volume / 100},alimiter=level=false")
        antes = f"-ss {inicio:.2f}" if inicio else ""
        if origem.startswith("http"):
            antes += " -reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -rw_timeout 15000000"
        self.inicio, self.quadros, self.engasgos = inicio, 0, 0
        super().__init__(
            origem,
            bitrate=256,
            codec="copy" if opus and not filtros else None,  # sem filtro, o som do YouTube passa intacto
            before_options=antes,
            options="-vn" + (f" -af {','.join(filtros)}" if filtros else ""),
        )

    def read(self):
        antes = time.monotonic()
        dados = super().read()
        if self.quadros and time.monotonic() - antes > 0.1:
            self.engasgos += 1
        self.quadros += bool(dados)
        return dados

    @property
    def segundos(self):
        return self.inicio + self.quadros * 0.02 * self.velocidade


# ---------- bot ----------

class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default(), allowed_mentions=discord.AllowedMentions.none())
        self.tree = app_commands.CommandTree(self)
        self.novidade = asyncio.Event()  # acorda o status do perfil
        self.atividade = None

    async def setup_hook(self):
        CACHE.mkdir(exist_ok=True)
        self.add_view(Controles())
        self.add_view(Retomar())
        await self.tree.sync()
        segundo_plano(girar_atividade())
        segundo_plano(cumprir_programas())

    async def on_ready(self):
        convite = discord.utils.oauth_url(self.user.id, permissions=discord.Permissions(
            view_channel=True, connect=True, speak=True, send_messages=True, embed_links=True, set_voice_channel_status=True))
        log.info("no ar como %s; convite: %s", self.user, convite)
        self.atividade = None  # uma conexão nova começa sem status
        for gid in radios:
            ligar(gid)

    async def on_voice_state_update(self, membro, antes, depois):
        """Se alguém arrastar o bot para outro canal, ele fica lá."""
        gid = str(membro.guild.id)
        s = sessoes.get(gid)
        if membro.id == self.user.id and depois.channel and gid in radios and s and not s.voz.locked():
            if radios[gid]["canal"] != depois.channel.id:
                radios[gid]["canal"] = depois.channel.id
                salvar()
                async with s.voz:  # a conexão cai quando o canal muda; entra de novo, em ordem
                    reaplicar(gid)
                    if vc := voz(gid):
                        await vc.disconnect(force=True)


bot = Bot()


@bot.tree.error
async def ao_errar(i: discord.Interaction, erro):
    log.error("comando %s falhou", i.command and i.command.name, exc_info=erro)
    enviar = i.followup.send if i.response.is_done() else i.response.send_message
    await enviar("Não consegui fazer isso agora. Tente de novo em alguns segundos.", ephemeral=True)


def atual(r):
    return r["lista"][r["pos"]]


def limpo(texto):
    """Título ou nome digitado, sem formatação e curto o bastante para uma linha."""
    return discord.utils.escape_markdown(texto[:80])


def contar(n):
    return "1 música" if n == 1 else f"{n} músicas"


# ---------- status do perfil ----------

def atividades():
    """Tocando: as músicas. Parado: frases que se alternam."""
    tocando = []
    for gid, s in sessoes.items():
        if s.audio and gid in radios:
            r = radios[gid]
            estado = "Pausado" if s.pausado else f"{contar(len(r['lista']))} na lista"
            tocando.append(discord.Activity(
                type=discord.ActivityType.listening, name=atual(r)["titulo"][:128], state=estado))
    if tocando:
        return tocando
    frases = ["Use /tocar para começar", "Use /buscar para escolher a música", "/efeito tem nightcore, 8D e karaokê",
              "/automatico escolhe músicas parecidas", "/letra mostra a letra da música",
              "/programar toca em horários marcados"]
    if extras["tocadas"]:
        frases.append(f"Já toquei {contar(extras['tocadas'])}")
    if extras["ultima"]:
        frases.append(f"Última: {extras['ultima']}"[:128])
    if n := sum(map(len, extras["playlists"].values())):
        frases.append("1 playlist salva" if n == 1 else f"{n} playlists salvas")
    return [discord.CustomActivity(f) for f in frases]


async def girar_atividade():
    await bot.wait_until_ready()
    n = 0
    while True:
        bot.novidade.clear()
        opcoes = atividades()
        nova = opcoes[n % len(opcoes)]
        n += 1
        if nova.to_dict() != bot.atividade:
            try:
                await bot.change_presence(activity=nova)
                bot.atividade = nova.to_dict()
            except Exception as e:  # sem conexão agora; tenta na próxima volta
                log.warning("status: %r", e)
        await asyncio.sleep(5)  # o Discord aceita 5 trocas a cada 20 s
        try:
            await asyncio.wait_for(bot.novidade.wait(), 15)
        except TimeoutError:
            pass


async def status_do_canal(canal_id, texto):
    canal = bot.get_channel(canal_id)
    if isinstance(canal, discord.VoiceChannel) and canal.permissions_for(canal.guild.me).set_voice_channel_status:
        await canal.edit(status=texto)


# ---------- cartão com botões ----------

def cartao(gid):
    r, s = radios[gid], sessoes[gid]
    m = atual(r)
    e = discord.Embed(title=m["titulo"][:256], url=link(m["id"]))
    e.set_author(name="Pausado" if s.pausado else "Tocando agora" if s.audio else "Carregando")
    e.set_thumbnail(url=f"https://i.ytimg.com/vi/{m['id']}/hqdefault.jpg")
    if not m.get("dur"):
        e.description = "Ao vivo"
    elif s.audio and not s.pausado:
        falta = max(m["dur"] - s.audio.segundos, 0) / s.audio.velocidade
        e.description = f"Dura {relogio(m['dur'])}, termina <t:{int(time.time() + falta)}:R>"
    else:
        e.description = f"Dura {relogio(m['dur'])}"
    if s.audio and s.letra and s.letra_de is m and r.get("letra", True):
        e.description += "\n\n" + trecho(s.letra, linha_em(s.letra, s.audio.segundos + ADIANTO))
        e.description += f"\n\nLetra: {s.letra_credito}"
    if len(r["lista"]) > 1:
        e.add_field(name="Próxima", value=limpo(r["lista"][(r["pos"] + 1) % len(r["lista"])]["titulo"]))
    rodape = [f"Música {r['pos'] + 1} de {len(r['lista'])}"]
    if r.get("volume", 100) != 100:
        rodape.append(f"volume {r['volume']}%")
    if r.get("efeito", "normal") != "normal":
        rodape.append(f"efeito {r['efeito']}")
    if r.get("repetir"):
        rodape.append("repetindo esta música")
    if r.get("auto"):
        rodape.append("automático ligado")
    if s.letra == [] and s.letra_de is m and m.get("dur") and r.get("letra", True):
        rodape.append("sem letra sincronizada")
    e.set_footer(text=", ".join(rodape))
    return e


class Controles(discord.ui.View):
    """Sem gid é a versão que atende os cliques depois de um reinício."""

    def __init__(self, gid=None):
        super().__init__(timeout=None)
        if gid:
            self.pausar.label = "Continuar" if sessoes[gid].pausado else "Pausar"
            self.repetir.label = "Repetir a lista" if radios[gid].get("repetir") else "Repetir esta música"
            self.letra.label = "Esconder letra" if radios[gid].get("letra", True) else "Mostrar letra"

    async def fazer(self, i, acao):
        gid = str(i.guild_id)
        if gid not in radios:
            return await i.response.send_message(NADA, ephemeral=True)
        seguir(i)
        acao(gid)
        salvar()
        bot.novidade.set()
        await i.response.edit_message(embed=cartao(gid), view=Controles(gid))

    @discord.ui.button(label="Voltar", custom_id="radio:voltar")
    async def voltar(self, i, _):
        await self.fazer(i, lambda gid: trocar(gid, -1))

    @discord.ui.button(label="Pausar", custom_id="radio:pausar", style=discord.ButtonStyle.primary)
    async def pausar(self, i, _):
        await self.fazer(i, lambda gid: pausar(gid, not sessoes[gid].pausado))

    @discord.ui.button(label="Pular", custom_id="radio:pular")
    async def pular(self, i, _):
        await self.fazer(i, lambda gid: trocar(gid, 1))

    @discord.ui.button(label="Embaralhar", custom_id="radio:embaralhar")
    async def embaralhar(self, i, _):
        await self.fazer(i, lambda gid: embaralhar(radios[gid]))

    @discord.ui.button(label="Repetir esta música", custom_id="radio:repetir")
    async def repetir(self, i, _):
        await self.fazer(i, lambda gid: radios[gid].update(repetir=not radios[gid].get("repetir")))

    @discord.ui.button(label="Esconder letra", custom_id="radio:letra", row=1)
    async def letra(self, i, _):
        await self.fazer(i, lambda gid: radios[gid].update(letra=not radios[gid].get("letra", True)))

    @discord.ui.button(label="Limpar fila", custom_id="radio:limpar", row=1)
    async def limpar(self, i, _):
        await limpar_fila(i)

    @discord.ui.button(label="Sair da call", custom_id="radio:sair", style=discord.ButtonStyle.danger, row=1)
    async def sair(self, i, _):
        if str(i.guild_id) not in radios:
            return await i.response.send_message(NADA, ephemeral=True)
        await sair(i)


async def atualizar_painel(gid):
    r = radios.get(gid)
    if not r or not r.get("painel"):
        return
    canal, mensagem = r["painel"]
    try:
        await bot.get_partial_messageable(canal).get_partial_message(mensagem).edit(
            embed=cartao(gid), view=Controles(gid))
    except (discord.NotFound, discord.Forbidden):  # apagaram a mensagem ou o canal
        if r.get("painel") == [canal, mensagem]:
            del r["painel"]


async def anunciar(gid, musica):
    """Manda o cartão no chat quando uma música começa, no lugar do cartão anterior."""
    r, s = radios[gid], sessoes[gid]
    async with s.anunciando:
        # a mesma em repetição não vira mensagem nova; e podem ter pulado enquanto esperava
        if s.anunciada is musica or radios.get(gid) is not r or atual(r) is not musica:
            return
        # sem nenhum comando desde que isto existe, usa o chat do próprio canal de voz
        chat = r.get("chat", r["canal"])
        mensagem = await bot.get_partial_messageable(chat).send(embed=cartao(gid), view=Controles(gid), silent=True)
        s.anunciada = musica
        if radios.get(gid) is not r:  # /parar no meio do envio
            return await mensagem.delete()
        await apagar_painel(r, [chat, mensagem.id])
        salvar()


async def apagar_painel(r, novo=None):
    painel = r.pop("painel", None)
    if novo:
        r["painel"] = novo
    if painel:
        try:
            await bot.get_partial_messageable(painel[0]).get_partial_message(painel[1]).delete()
        except (discord.NotFound, discord.Forbidden):
            pass  # já não existe


def mudou(gid):
    """Chame depois de qualquer mudança: grava, atualiza o cartão e o status e adianta a próxima."""
    salvar()
    bot.novidade.set()
    segundo_plano(preparar(gid))
    segundo_plano(atualizar_painel(gid))


# ---------- letra ----------

ADIANTO = 0.5  # segundos entre mandar a edição e ela aparecer na tela de quem ouve


def trecho(letra, n):
    """A linha de agora em destaque, entre a anterior e as duas seguintes."""
    def linha(k):
        texto = letra[k][1] if 0 <= k < len(letra) else ""
        return discord.utils.escape_markdown(texto[:200]) or "♪"
    return "\n".join([linha(n - 1), f"**{linha(n)}**", linha(n + 1), linha(n + 2)])


async def passar_letra(gid, musica, audio):
    r, s = radios[gid], sessoes[gid]
    if s.letra_de is not musica:
        s.letra_de, s.letra = musica, None
        achada = await letras.sincronizada(musica) if musica.get("dur") else ([], "")
        if s.letra_de is not musica:
            return
        s.letra, s.letra_credito = achada
        async with s.anunciando:  # o cartão desta música pode ainda estar sendo enviado
            await atualizar_painel(gid)
    mostrada = None
    while s.audio is audio and s.letra != []:
        if s.letra and r.get("letra", True) and not s.pausado:
            n = linha_em(s.letra, audio.segundos + ADIANTO)
            vc = voz(gid)
            if n != mostrada and vc and len(vc.channel.voice_states) > 1:  # sozinho no canal, não gasta edições
                mostrada = n
                try:
                    await atualizar_painel(gid)
                except Exception as e:
                    log.warning("letra não atualizou: %r", e)
                await asyncio.sleep(1)  # o Discord aceita 5 edições a cada 5 s
        await asyncio.sleep(0.2)


# ---------- player ----------

def voz(gid):
    guild = bot.get_guild(int(gid))
    return guild and guild.voice_client


def cortar(gid, recomecar=None):
    """Encerra o áudio; o player segue para a posição atual da lista ou recomeça a mesma música."""
    s = sessoes[gid]
    if s.audio or s.recomecar is not None:  # já cortado e esperando recomeçar: vale o último pedido
        s.recomecar = recomecar
    if s.audio:
        s.cortado = True
        s.audio = None
        voz(gid).stop()


def trocar(gid, passo):
    avancar(radios[gid], passo)
    sessoes[gid].pausado = False
    cortar(gid)


def reaplicar(gid):
    """Recomeça do ponto atual com o volume, o efeito e o canal novos."""
    if audio := sessoes[gid].audio:
        cortar(gid, audio.segundos if atual(radios[gid]).get("dur") else 0)


def pausar(gid, sim):
    s = sessoes[gid]
    s.pausado = sim
    if s.audio:
        voz(gid).pause() if sim else voz(gid).resume()


def ligar(gid):
    s = sessoes.setdefault(gid, Sessao())
    if not s.tarefa or s.tarefa.done():
        s.tarefa = asyncio.create_task(tocar_sempre(gid))


async def conectar(gid):
    """Entra no canal da rádio, ou muda para ele se estiver em outro."""
    async with sessoes[gid].voz:
        canal_id = radios[gid]["canal"]
        canal = bot.get_channel(canal_id)
        if not canal:
            raise RuntimeError(f"canal {canal_id} não existe ou o bot saiu do servidor {gid}")
        vc = canal.guild.voice_client
        if vc and vc.is_connected() and vc.channel.id == canal_id:
            return vc
        if vc:  # sair e entrar: com move_to a conexão cai e a música é cortada
            segundo_plano(status_do_canal(vc.channel.id, None))
            await vc.disconnect(force=True)
            segundo_plano(status_do_canal(canal_id, atual(radios[gid])["titulo"][:500]))
        return await canal.connect(self_deaf=True)


def pode_falar(canal):
    pode = canal.permissions_for(canal.guild.me)
    return pode.view_channel and pode.connect and pode.speak


def ir_para(gid, canal_id):
    if radios[gid]["canal"] != canal_id:
        radios[gid]["canal"] = canal_id
        if gid in sessoes:
            reaplicar(gid)


def seguir(i):
    """Quem controla o bot de outro canal de voz leva o bot junto."""
    canal = i.user.voice and i.user.voice.channel
    if canal and pode_falar(canal):
        ir_para(str(i.guild_id), canal.id)


async def preparar(gid):
    """Completa a lista no modo automático e baixa a próxima."""
    r = radios.get(gid)
    if not r:
        return
    if r.get("auto") and r["pos"] == len(r["lista"]) - 1:
        id_ = atual(r)["id"]
        mix = await listar(f"{link(id_)}&list=RD{id_}", "--playlist-items", ":25")
        ja = {m["id"] for m in r["lista"]}
        novas = [m for m in mix if m["id"] not in ja][:10]
        if not novas or r["pos"] != len(r["lista"]) - 1:  # nada novo, ou a lista já cresceu enquanto buscava
            return
        r["lista"] += novas
        while len(r["lista"]) > 500 and r["pos"] > 0:  # ligado o ano todo, a lista não pode crescer sem fim
            remover(r, 0)
        return mudou(gid)
    proxima = r["lista"][(r["pos"] + 1) % len(r["lista"])]
    if proxima.get("dur") and proxima["dur"] <= MAX_BAIXAR:
        await fonte(proxima)


async def tocar_sempre(gid):
    r, s = radios[gid], sessoes[gid]
    falhas = 0
    while True:
        musica = atual(r)
        inicio, s.recomecar = s.recomecar or 0, None
        tocou, origem = False, ""
        try:
            origem, opus = await fonte(musica)
            vc = await conectar(gid)
            if atual(r) is not musica:  # pularam ou tiraram enquanto carregava
                continue
            audio = Audio(origem, opus, r, inicio)
            fim = asyncio.Event()
            loop = asyncio.get_running_loop()
            s.cortado = False
            vc.play(audio, after=lambda erro: loop.call_soon_threadsafe(fim.set))
            s.audio = audio
            if s.pausado:
                vc.pause()
            if not inicio:
                log.info("tocando %s", musica["titulo"])
                segundo_plano(status_do_canal(r["canal"], musica["titulo"][:500]))
                segundo_plano(anunciar(gid, musica))
            segundo_plano(passar_letra(gid, musica, audio))
            mudou(gid)
            await fim.wait()
            tocou = s.cortado or inicio > 0 or audio.quadros > 250  # 5 s de som
            if audio.engasgos:
                log.warning("%d engasgos em %s", audio.engasgos, musica["titulo"])
        except Exception as e:
            log.warning("falhou %s: %r", musica["titulo"], e)
        finally:
            s.audio = None
        if tocou and s.recomecar is not None:
            continue
        if atual(r) is musica and not (tocou and r.get("repetir")):
            avancar(r)
        if tocou:
            falhas = 0
            extras["tocadas"] += 1
            extras["ultima"] = musica["titulo"]
            salvar()
            continue
        if origem and not origem.startswith("http"):  # o arquivo baixado pode estar corrompido
            Path(origem).unlink(missing_ok=True)
        falhas += 1
        if falhas % 5 == 0:  # o YouTube muda e quebra o yt-dlp antigo
            log.warning("%d falhas seguidas, atualizando o yt-dlp", falhas)
            try:
                await executar(sys.executable, "-m", "pip", "install", "-qU", "yt-dlp[default,deno]")
            except Exception as e:
                log.warning("não atualizou: %r", e)
        await asyncio.sleep(min(2**falhas, 300))


# ---------- comandos ----------

NADA = "Não tem nada tocando. Entre em um canal de voz e use /tocar."
Quando = Literal["depois da atual", "agora", "no fim da lista"]


def comando(descricao):
    def decorar(f):
        # buscar_, pausar_... têm o _ só para não colidir com a função de mesmo nome
        return bot.tree.command(name=f.__name__.rstrip("_"), description=descricao)(app_commands.guild_only()(f))
    return decorar


async def pode_tocar(i):
    canal = i.user.voice and i.user.voice.channel
    if not canal:
        aviso = "Entre em um canal de voz primeiro."
    elif pode_falar(canal):
        return True
    else:
        aviso = f"Não tenho permissão para entrar e falar em {canal.mention}."
    await i.response.send_message(aviso, ephemeral=True)
    return False


def incluir(gid, canal_id, chat, novas, quando):
    """Põe as músicas na rádio do servidor, criando se preciso; devolve se criou."""
    criou = gid not in radios
    r = radios.setdefault(gid, {"canal": canal_id, "lista": [], "pos": 0})
    r["chat"] = chat
    if quando == "no fim da lista":
        r["lista"] += novas
    else:
        adicionar(r, novas)
    ir_para(gid, canal_id)
    ligar(gid)
    if quando == "agora" and not criou:
        trocar(gid, 1)
    mudou(gid)
    return criou


async def colocar(i, novas, quando="depois da atual"):
    """Põe as músicas na rádio de quem pediu e devolve o que dizer."""
    gid = str(i.guild_id)
    canal = i.user.voice and i.user.voice.channel
    if not canal:
        return "Você saiu do canal de voz. Entre de novo e repita."
    ja = len(radios[gid]["lista"]) if gid in radios else 0
    novas = [dict(m) for m in novas[: MAX_LISTA - ja]]
    if not novas:
        return f"A lista já tem {MAX_LISTA} músicas, que é o limite. Tire algumas com /remover."
    criou = incluir(gid, canal.id, i.channel_id, novas, quando)
    oque = f"**{limpo(novas[0]['titulo'])}**" if len(novas) == 1 else contar(len(novas))
    if criou or quando == "agora":
        return f"Tocando {oque}."
    return f"Adicionei {oque} {quando}."


async def radio_ou_aviso(i, controla=True):
    gid = str(i.guild_id)
    if gid in radios:
        radios[gid]["chat"] = i.channel_id  # o cartão da próxima música vai para onde a pessoa está
        if controla:
            seguir(i)
        return gid, radios[gid]
    await i.response.send_message(NADA, ephemeral=True)
    return None, None


async def posicao_ou_aviso(i, r, *posicoes):
    if all(1 <= p <= len(r["lista"]) for p in posicoes):
        return True
    await i.response.send_message(f"A lista vai de 1 a {len(r['lista'])}. Veja os números em /fila.", ephemeral=True)
    return False


@comando("Toca uma música, playlist ou live do YouTube, 24 horas por dia")
@app_commands.describe(musica="Link do YouTube ou nome para buscar", quando="Padrão: depois da atual")
async def tocar(i: discord.Interaction, musica: str, quando: Quando = "depois da atual"):
    if not await pode_tocar(i):
        return
    await i.response.defer()
    try:
        novas = await buscar(musica)
    except Exception as e:
        log.warning("busca falhou %r: %r", musica, e)
        novas = []
    if not novas:
        return await i.followup.send("Não achei isso no YouTube. Links de outros sites não funcionam: tente pelo nome.")
    await i.followup.send(await colocar(i, novas, quando))


class Escolha(discord.ui.View):
    mensagem = None

    def __init__(self, achadas, quando):
        super().__init__(timeout=300)
        self.achadas, self.quando = achadas, quando
        self.menu.options = [
            discord.SelectOption(label=m["titulo"][:100], value=str(n),
                                 description=relogio(m["dur"]) if m["dur"] else "Ao vivo")
            for n, m in enumerate(achadas)
        ]

    @discord.ui.select(placeholder="Escolha uma música")
    async def menu(self, i, menu):
        self.stop()
        texto = await colocar(i, [self.achadas[int(menu.values[0])]], self.quando)
        await i.response.edit_message(content=texto, view=None)

    async def on_timeout(self):
        if self.mensagem:
            await self.mensagem.edit(content="A busca expirou. Use /buscar de novo.", view=None)


@comando("Busca no YouTube e deixa você escolher entre 10 resultados")
@app_commands.describe(texto="Nome da música ou do artista", quando="Padrão: depois da atual")
@app_commands.rename(texto="nome")
async def buscar_(i: discord.Interaction, texto: str, quando: Quando = "depois da atual"):
    if not await pode_tocar(i):
        return
    await i.response.defer()
    try:
        achadas = await buscar(texto, 10)
    except Exception as e:
        log.warning("busca falhou %r: %r", texto, e)
        achadas = []
    if not achadas:
        return await i.followup.send("Não achei nada com esse nome no YouTube.")
    escolha = Escolha(achadas[:25], quando)
    escolha.mensagem = await i.followup.send(f"Resultados para **{limpo(texto)}**", view=escolha, wait=True)


@comando("Abre o cartão da música atual, com botões; ele se atualiza sozinho")
async def tocando(i: discord.Interaction):
    gid, r = await radio_ou_aviso(i, controla=False)
    if r:
        await i.response.send_message(embed=cartao(gid), view=Controles(gid))
        mensagem = await i.original_response()
        r["chat"] = i.channel_id
        await apagar_painel(r, [i.channel_id, mensagem.id])
        salvar()


@comando("Pula para a próxima música")
async def pular(i: discord.Interaction):
    gid, r = await radio_ou_aviso(i)
    if r:
        trocar(gid, 1)
        mudou(gid)
        await i.response.send_message(f"Pulei. Agora: **{limpo(atual(r)['titulo'])}**.")


@comando("Volta para a música anterior")
async def voltar(i: discord.Interaction):
    gid, r = await radio_ou_aviso(i)
    if r:
        trocar(gid, -1)
        mudou(gid)
        await i.response.send_message(f"Voltei para **{limpo(atual(r)['titulo'])}**.")


@comando("Vai direto para uma música da lista")
@app_commands.describe(numero="Número da música em /fila")
async def ir(i: discord.Interaction, numero: int):
    gid, r = await radio_ou_aviso(i)
    if r and await posicao_ou_aviso(i, r, numero):
        mesma = r["pos"] == numero - 1
        r["pos"] = numero - 1
        sessoes[gid].pausado = False
        cortar(gid, 0 if mesma else None)
        mudou(gid)
        await i.response.send_message(f"Agora: **{limpo(atual(r)['titulo'])}**.")


@comando("Vai para um ponto da música atual")
@app_commands.describe(ponto="Por exemplo 1:30")
async def tempo(i: discord.Interaction, ponto: str):
    gid, r = await radio_ou_aviso(i)
    if not r:
        return
    seg, dur = ler_tempo(ponto), atual(r).get("dur")
    if not dur:
        aviso = "Não dá para mudar o ponto de uma live."
    elif seg is None or seg >= dur:
        aviso = f"Escreva um tempo entre 0:00 e {relogio(dur - 1)}, por exemplo 1:30."
    elif not sessoes[gid].audio and sessoes[gid].recomecar is None:
        aviso = "A música ainda está carregando. Tente em alguns segundos."
    else:
        cortar(gid, seg)
        return await i.response.send_message(f"Fui para {relogio(seg)}.")
    await i.response.send_message(aviso, ephemeral=True)


@comando("Pausa a música")
async def pausar_(i: discord.Interaction):
    gid, r = await radio_ou_aviso(i)
    if r:
        pausar(gid, True)
        mudou(gid)
        await i.response.send_message("Pausei. Use /continuar para voltar.")


@comando("Continua a música pausada")
async def continuar(i: discord.Interaction):
    gid, r = await radio_ou_aviso(i)
    if r:
        pausar(gid, False)
        mudou(gid)
        await i.response.send_message(f"Tocando **{limpo(atual(r)['titulo'])}**.")


@comando("Mostra a lista de músicas")
@app_commands.describe(pagina="Padrão: a página da música atual")
async def fila(i: discord.Interaction, pagina: int | None = None):
    _, r = await radio_ou_aviso(i, controla=False)
    if not r:
        return
    por_pagina = 15
    total = -(-len(r["lista"]) // por_pagina)
    pagina = min(max(pagina or r["pos"] // por_pagina + 1, 1), total)
    comeco = (pagina - 1) * por_pagina
    linhas = [f"{contar(len(r['lista']))}, página {pagina} de {total}"]
    for n, m in enumerate(r["lista"][comeco : comeco + por_pagina], comeco):
        texto = f"{n + 1}\\. {limpo(m['titulo'])}" + (f" ({relogio(m['dur'])})" if m.get("dur") else "")
        linhas.append(f"**{texto}, tocando agora**" if n == r["pos"] else texto)
    await i.response.send_message(embed=discord.Embed(title="Lista", description="\n".join(linhas)[:4096]))


@comando("Tira uma música da lista")
@app_commands.describe(numero="Número da música em /fila. Padrão: a atual")
async def remover_(i: discord.Interaction, numero: int | None = None):
    gid, r = await radio_ou_aviso(i)
    if not r:
        return
    n = r["pos"] if numero is None else numero - 1
    if not await posicao_ou_aviso(i, r, n + 1):
        return
    if len(r["lista"]) == 1:
        return await i.response.send_message("É a única música da lista. Use /parar.", ephemeral=True)
    era_atual = n == r["pos"]
    musica = remover(r, n)
    if era_atual:
        cortar(gid)
    mudou(gid)
    await i.response.send_message(f"Tirei **{limpo(musica['titulo'])}**.")


class Desfazer(discord.ui.View):
    def __init__(self, r, antiga):
        super().__init__(timeout=600)
        self.r, self.antiga = r, antiga

    @discord.ui.button(label="Desfazer")
    async def desfazer(self, i, _):
        gid = str(i.guild_id)
        if radios.get(gid) is not self.r:
            return await i.response.send_message("Essa fila não está mais tocando.", ephemeral=True)
        self.stop()
        restaurar(self.r, self.antiga)
        mudou(gid)
        await i.response.edit_message(content=f"Fila de volta ({contar(len(self.r['lista']))}).", view=None)


async def limpar_fila(i):
    gid, r = await radio_ou_aviso(i)
    if not r:
        return
    if len(r["lista"]) == 1:
        return await i.response.send_message("A fila já está vazia. Só tem a música atual.", ephemeral=True)
    antiga = limpar(r)
    mudou(gid)
    await i.response.send_message(
        f"Limpei a fila ({contar(len(antiga) - 1)}). **{limpo(atual(r)['titulo'])}** continua tocando.",
        view=Desfazer(r, antiga))


@comando("Tira todas as músicas da fila, menos a que está tocando")
async def limpar_(i: discord.Interaction):
    await limpar_fila(i)


@comando("Muda uma música de lugar na lista")
@app_commands.describe(de="Número atual em /fila", para="Número novo")
async def mover_(i: discord.Interaction, de: int, para: int):
    gid, r = await radio_ou_aviso(i)
    if r and await posicao_ou_aviso(i, r, de, para):
        musica = r["lista"][de - 1]
        mover(r, de - 1, para - 1)
        mudou(gid)
        await i.response.send_message(f"**{limpo(musica['titulo'])}** agora é a número {para}.")


@comando("Embaralha a lista sem interromper a música atual")
async def embaralhar_(i: discord.Interaction):
    gid, r = await radio_ou_aviso(i)
    if r:
        embaralhar(r)
        mudou(gid)
        await i.response.send_message("Embaralhei a lista.")


@comando("Escolhe entre repetir a lista toda ou só a música atual")
async def repetir(i: discord.Interaction, modo: Literal["lista", "música"]):
    gid, r = await radio_ou_aviso(i)
    if r:
        r["repetir"] = modo == "música"
        mudou(gid)
        await i.response.send_message(
            f"Repetindo **{limpo(atual(r)['titulo'])}**." if r["repetir"] else "Repetindo a lista toda.")


@comando("Quando a lista acaba, adiciona músicas parecidas em vez de repetir")
async def automatico(i: discord.Interaction, modo: Literal["ligado", "desligado"]):
    gid, r = await radio_ou_aviso(i)
    if r:
        r["auto"] = modo == "ligado"
        mudou(gid)
        await i.response.send_message(
            "Ligado: no fim da lista entram músicas parecidas." if r["auto"] else "Desligado: a lista volta ao começo.")


@comando("Muda o volume para todo mundo")
@app_commands.describe(porcento="100 é o som original, com a melhor qualidade")
async def volume(i: discord.Interaction, porcento: app_commands.Range[int, 1, 200]):
    gid, r = await radio_ou_aviso(i)
    if r:
        r["volume"] = porcento
        reaplicar(gid)
        mudou(gid)
        await i.response.send_message(f"Volume em {porcento}%.")


@comando("Muda o som: grave, nightcore, lento, 8D, karaokê ou volume nivelado")
@app_commands.choices(som=[app_commands.Choice(name=e, value=e) for e in EFEITOS])
async def efeito(i: discord.Interaction, som: str):
    gid, r = await radio_ou_aviso(i)
    if r:
        r["efeito"] = som
        reaplicar(gid)
        mudou(gid)
        await i.response.send_message("Som original de volta." if som == "normal" else f"Efeito {som} ligado.")


@comando("Mostra a letra da música atual")
@app_commands.describe(busca="Padrão: a música que está tocando")
async def letra(i: discord.Interaction, busca: str | None = None):
    dur = None
    if not busca:
        gid, r = await radio_ou_aviso(i, controla=False)
        if not r:
            return
        s, dur = sessoes[gid], atual(r).get("dur")
        artista, nome = letras.artista_e_nome(atual(r))
        if s.letra and s.letra_de is atual(r):  # a mesma que passa no cartão
            return await i.response.send_message(embed=folha(
                f"{artista}: {nome}", "\n".join(linha for _, linha in s.letra), s.letra_credito))
        busca = f"{artista} {nome}"
    await i.response.defer()
    try:
        async with letras.sessao() as http:
            achadas = [a for a in await letras.procurar_texto(http, busca) if a.get("plainLyrics")]
    except Exception as e:
        log.warning("letra falhou %r: %r", busca, e)
        return await i.followup.send("O site de letras não respondeu. Tente de novo daqui a pouco.")
    if not achadas:
        return await i.followup.send("Não achei a letra. Tente /letra com o artista e o nome da música.")
    a = letras.mais_proxima(achadas, dur) if dur else achadas[0]
    await i.followup.send(embed=folha(f"{a['artistName']}: {a['trackName']}", a["plainLyrics"],
                                      "[LRCLIB](https://lrclib.net)"))


def folha(titulo, texto, credito):
    texto = discord.utils.escape_markdown(texto)
    if len(texto) > 3700:
        texto = texto[:3700] + "\n[continua]"
    return discord.Embed(title=titulo[:256], description=f"{texto}\n\nLetra: {credito}")


class Retomar(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Voltar a tocar a lista", custom_id="radio:retomar")
    async def retomar(self, i, _):
        gid = str(i.guild_id)
        if gid in radios:
            return await i.response.send_message("Já tem outra lista tocando.", ephemeral=True)
        if gid not in extras["paradas"]:
            return await i.response.send_message("Essa lista não está mais guardada.", ephemeral=True)
        radios[gid] = extras["paradas"].pop(gid)
        radios[gid]["chat"] = i.channel_id
        seguir(i)
        ligar(gid)
        mudou(gid)
        await i.response.edit_message(content="Lista de volta.", view=None)


async def sair(i):
    gid = str(i.guild_id)
    r = extras["paradas"][gid] = radios.pop(gid)
    sessoes.pop(gid).tarefa.cancel()
    mudou(gid)
    await i.response.defer()
    segundo_plano(status_do_canal(r["canal"], None))
    if i.guild.voice_client:
        await i.guild.voice_client.disconnect(force=True)
    await apagar_painel(r)
    await i.followup.send(f"Saí da call e guardei a lista ({contar(len(r['lista']))}).", view=Retomar())


@comando("Para a música e sai da call; a lista fica guardada")
async def parar(i: discord.Interaction):
    _, r = await radio_ou_aviso(i, controla=False)
    if r:
        await sair(i)


playlist = app_commands.Group(name="playlist", description="Listas salvas deste servidor", guild_only=True)
bot.tree.add_command(playlist)
Nome = app_commands.Range[str, 1, 50]


def salvas(i):
    return extras["playlists"].setdefault(str(i.guild_id), {})


async def completar(i: discord.Interaction, digitado: str):
    return [app_commands.Choice(name=n, value=n) for n in salvas(i) if digitado.lower() in n.lower()][:25]


async def salva_ou_aviso(i, nome):
    if nome in salvas(i):
        return True
    await i.response.send_message("Não existe playlist com esse nome. Veja os nomes em /playlist ver.", ephemeral=True)
    return False


@playlist.command(name="salvar", description="Salva a lista atual com um nome")
async def playlist_salvar(i: discord.Interaction, nome: Nome):
    _, r = await radio_ou_aviso(i, controla=False)
    if not r:
        return
    if nome in salvas(i):
        aviso = "Já existe uma playlist com esse nome. Escolha outro ou apague a antiga."
    elif len(salvas(i)) >= 50:
        aviso = "Este servidor já tem 50 playlists, que é o limite. Apague alguma antes."
    else:
        salvas(i)[nome] = [{k: v for k, v in m.items() if k != "programa"} for m in r["lista"]]
        salvar()
        return await i.response.send_message(f"Salvei **{limpo(nome)}** com {contar(len(r['lista']))}.")
    await i.response.send_message(aviso, ephemeral=True)


@playlist.command(name="tocar", description="Toca uma playlist salva")
@app_commands.autocomplete(nome=completar)
async def playlist_tocar(i: discord.Interaction, nome: str, quando: Quando = "depois da atual"):
    if await salva_ou_aviso(i, nome) and await pode_tocar(i):
        await i.response.defer()
        await i.followup.send(await colocar(i, salvas(i)[nome], quando))


@playlist.command(name="ver", description="Mostra as playlists salvas")
async def playlist_ver(i: discord.Interaction):
    linhas = [f"**{limpo(n)}**: {contar(len(lista))}" for n, lista in salvas(i).items()]
    if not linhas:
        return await i.response.send_message(
            "Nenhuma playlist salva. Monte uma lista e use /playlist salvar.", ephemeral=True)
    await i.response.send_message(embed=discord.Embed(title="Playlists", description="\n".join(linhas)[:4096]))


@playlist.command(name="apagar", description="Apaga uma playlist salva")
@app_commands.autocomplete(nome=completar)
async def playlist_apagar(i: discord.Interaction, nome: str):
    if await salva_ou_aviso(i, nome):
        n = len(salvas(i).pop(nome))
        salvar()
        await i.response.send_message(f"Apaguei a playlist **{limpo(nome)}** ({contar(n)}).")


# ---------- programação ----------

programar = app_commands.Group(name="programar", description="Músicas em horários marcados", guild_only=True)
bot.tree.add_command(programar)


def resumo(p):
    return f"**{limpo(p['nome'])}**, {p['dias']} às {p['hora']}"


async def tocar_programa(gid, p):
    novas = extras["playlists"].get(gid, {}).get(p["busca"], [])
    for espera in (0, 20, 60):
        if novas:
            break
        await asyncio.sleep(espera)
        try:
            novas = await buscar(p["busca"])
        except Exception as e:
            log.warning("programa falhou %r: %r", p["busca"], e)
    if p not in extras["programas"].get(gid, []):  # apagaram enquanto procurava
        return
    r = radios.get(gid)
    novas = [m | {"programa": p["id"]} for m in novas[: MAX_LISTA - (len(r["lista"]) if r else 0)]]
    if not novas:
        chat = bot.get_partial_messageable(p["chat"])
        await chat.send(f"Não consegui tocar a programação {resumo(p)}. O YouTube não respondeu ou a lista está cheia.")
        return
    log.info("programa %s %s", p["hora"], p["nome"])
    # as de ontem saem, senão a lista cresceria todo dia
    velhas = [m for m in r["lista"] if m.get("programa") == p["id"]] if r else []
    # se já está tocando, fica no canal em que está
    incluir(gid, r["canal"] if r else p["canal"], r.get("chat", p["chat"]) if r else p["chat"], novas, "agora")
    r = radios[gid]
    r["repetir"] = False  # repetindo uma música, o programa nunca passaria da primeira
    for velha in velhas:
        remover(r, next(n for n, m in enumerate(r["lista"]) if m is velha))
    mudou(gid)


async def cumprir_programas():
    await bot.wait_until_ready()
    visto = datetime.now(FUSO) - timedelta(minutes=2)  # cobre o que venceu durante um reinício
    while True:
        agora = datetime.now(FUSO)
        for gid, programas in extras["programas"].items():
            for p in programas:
                if venceu(p, visto, agora):
                    segundo_plano(tocar_programa(gid, p))
        visto = agora
        await asyncio.sleep(5)


@programar.command(name="criar", description="Toca algo sozinho em um horário, toda semana ou todo dia")
@app_commands.describe(musica="Link do YouTube, nome para buscar ou uma playlist salva", hora="Horário de Brasília, por exemplo 7:30",
                       canal="Padrão: o canal de voz em que você está")
@app_commands.autocomplete(musica=completar)
async def programar_criar(i: discord.Interaction, musica: app_commands.Range[str, 1, 200], hora: str,
                          dias: Literal[tuple(DIAS)], canal: discord.VoiceChannel | None = None):
    programas = extras["programas"].setdefault(str(i.guild_id), [])
    canal = canal or (i.user.voice and i.user.voice.channel)
    certa = ler_hora(hora)
    if not certa:
        aviso = "Escreva a hora entre 0:00 e 23:59, por exemplo 7:30."
    elif not canal:
        aviso = "Entre em um canal de voz ou escolha um na opção canal."
    elif not pode_falar(canal):
        aviso = f"Não tenho permissão para entrar e falar em {canal.mention}."
    elif len(programas) >= 25:
        aviso = "Este servidor já tem 25 horários, que é o limite. Apague algum antes."
    else:
        await i.response.defer()
        nome = musica
        if musica not in salvas(i):
            try:
                achadas = await buscar(musica)
            except Exception as e:
                log.warning("busca falhou %r: %r", musica, e)
                achadas = []
            if not achadas:
                return await i.followup.send("Não achei isso no YouTube. Nada foi programado.")
            if musica.startswith("http"):
                nome = achadas[0]["titulo"] if len(achadas) == 1 else f"playlist com {contar(len(achadas))}"
        p = {"id": time.time_ns(), "hora": certa, "dias": dias, "busca": musica, "nome": nome,
             "canal": canal.id, "chat": i.channel_id}
        programas.append(p)
        salvar()
        return await i.followup.send(
            f"Programei {resumo(p)} (horário de Brasília). Se eu estiver fora da call, entro em {canal.mention}.")
    await i.response.send_message(aviso, ephemeral=True)


@programar.command(name="ver", description="Mostra os horários programados")
async def programar_ver(i: discord.Interaction):
    linhas = [f"{n}\\. {resumo(p)}, <#{p['canal']}>"
              for n, p in enumerate(extras["programas"].get(str(i.guild_id), []), 1)]
    if not linhas:
        return await i.response.send_message("Nada programado. Use /programar criar.", ephemeral=True)
    await i.response.send_message(embed=discord.Embed(title="Programação", description="\n".join(linhas)[:4096]))


@programar.command(name="apagar", description="Apaga um horário programado")
@app_commands.describe(numero="Número em /programar ver")
async def programar_apagar(i: discord.Interaction, numero: int):
    programas = extras["programas"].get(str(i.guild_id), [])
    if not 1 <= numero <= len(programas):
        return await i.response.send_message("Não existe esse número. Veja em /programar ver.", ephemeral=True)
    p = programas.pop(numero - 1)
    salvar()
    await i.response.send_message(f"Apaguei {resumo(p)}.")


@comando("Mostra todos os comandos")
async def ajuda(i: discord.Interaction):
    linhas = [f"**/{c.qualified_name}**: {c.description}" for c in bot.tree.walk_commands()
              if isinstance(c, app_commands.Command)]
    await i.response.send_message(embed=discord.Embed(title="Comandos", description="\n".join(linhas)), ephemeral=True)


if __name__ == "__main__":
    bot.run(os.environ["DISCORD_TOKEN"], root_logger=True)
