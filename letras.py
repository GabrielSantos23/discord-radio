"""Letra sincronizada: tenta Better Lyrics, Unison, BiniLyrics, QQ Music e LRCLIB, nessa ordem."""
import html
import logging
import re
from urllib.parse import quote
from xml.etree import ElementTree

import aiohttp

from radio import ler_letra

log = logging.getLogger("radio")
# o lrc.red pede também um e-mail de contato aqui; sem ele, pode bloquear quem fizer pedidos demais
AGENTE = {"User-Agent": "discord-radio/1.0"}
BETTER = "https://api.betterlyrics.org"  # só o que está em docs.betterlyrics.org; o resto exige autorização
UNISON = "https://unison.betterlyrics.org"
TOLERANCIA = 4  # segundos; com outra duração é outra versão, e a letra passaria fora de hora

guardadas = {}  # {id do vídeo: (letra, crédito)}; a lista gira o dia todo e não precisa pedir de novo


def sessao():
    return aiohttp.ClientSession(headers=AGENTE, timeout=aiohttp.ClientTimeout(total=15))


async def pegar(http, url, **params):
    """O JSON ou texto da resposta; None se o site não tem a música."""
    async with http.get(url, params=params) as resp:
        if resp.status in (401, 404):  # 401 no Better Lyrics: não está no cache público deles
            return None
        resp.raise_for_status()
        return await resp.json() if "json" in resp.content_type else await resp.text()


def artista_e_nome(musica):
    nome = re.sub(r"[(\[].*?[)\]]|#\S+|(clipe|v[ií]deo|[aá]udio)\s+oficial|official\s+(music\s+)?(video|audio)",
                  " ", musica["titulo"], flags=re.I)
    artista = re.sub(r"\s+Official$|(?<=[a-z])(Official|Music|TV)$", "", (musica.get("autor") or "").strip())
    if " - " in nome:
        artista, nome = nome.split(" - ", 1)
    nome = re.sub(r"\s(feat|ft)\.?\s.*", "", nome, flags=re.I)
    return " ".join(artista.split()), " ".join(nome.split())


def mais_proxima(achadas, dur):
    """A de duração mais próxima costuma ser a versão certa."""
    return min(achadas, key=lambda a: abs((a.get("duration") or 0) - dur))


def segundos(tempo):
    """'1:02:03.5', '2:03.5' ou '3.5' em segundos."""
    total = 0
    for parte in tempo.removesuffix("s").split(":"):
        total = total * 60 + float(parte)
    return total


def ler_ttml(ttml, dur=None):
    """Linhas do TTML; vazio se não tem tempo ou se é de uma versão com outra duração."""
    def texto(e):
        partes = [e.text or ""]
        for filho in e:
            if not any(k.endswith("}role") for k in filho.attrib):  # segunda voz, tradução e romanização
                partes.append(texto(filho))
            partes.append(filho.tail or "")
        return "".join(partes)

    raiz = ElementTree.fromstring(ttml)
    corpo = raiz.find("{*}body")
    if corpo is None or dur and corpo.get("dur") and abs(segundos(corpo.get("dur")) - dur) > TOLERANCIA:
        return []
    letra, fim = [], None
    for p in corpo.findall(".//{*}p"):
        linha = " ".join(texto(p).split())
        if not p.get("begin") or not linha:
            continue
        inicio = segundos(p.get("begin"))
        if fim is not None and inicio - fim > 5:
            letra.append((fim, ""))  # trecho sem voz
        letra.append((inicio, linha))
        fim = segundos(p.get("end")) if p.get("end") else None
    return sorted(letra)


def ler_qrc(xml):
    """Linhas do formato do QQ Music, sem o título e os créditos do começo."""
    achado = re.search(r'LyricContent="(.*?)"\s*/?>', xml, re.S)
    letra = []
    for ms, linha in re.findall(r"^\[(\d+),\d+\](.*)$", html.unescape(achado[1]) if achado else "", re.M):
        linha = " ".join(re.sub(r"\(\d+,\d+\)", "", linha).split())
        credito = re.match(r"(作词|作曲|编曲|制作人|词|曲|[^:：]*\b(by|producers?|engineers?))\s*[:：]", linha, re.I)
        if credito or not letra and " - " in linha:
            continue
        linha = re.sub(r"^[^：]{1,30}：\s*", "", linha)  # nome de quem canta
        if linha:
            letra.append((int(ms) / 1000, linha))
    return letra


# ---------- sites ----------

class Busca:
    def __init__(self, http, musica):
        self.http, self.id, self.dur = http, musica["id"], musica["dur"]
        self.artista, self.nome = artista_e_nome(musica)
        self.pedido = {"s": self.nome, "a": self.artista, "d": str(int(self.dur))}
        self._bini = None

    async def bini(self):
        """A gravação certa no BiniLyrics, que também diz o álbum para o Better Lyrics e o QQ."""
        if self._bini is None:
            r = await pegar(self.http, "https://lrc.red/api/v1", track=self.nome, artist=self.artista)
            achadas = (r or {}).get("results")
            a = mais_proxima(achadas, self.dur) if achadas else {}
            self._bini = a if a and abs(a["duration"] - self.dur) <= TOLERANCIA else {}
        return self._bini

    async def com_album(self, url):
        album = (await self.bini()).get("album_name")
        return await pegar(self.http, url, **self.pedido, **({"al": album} if album else {}))

    async def better_lyrics(self):
        url = BETTER + "/getLyrics"
        r = await pegar(self.http, url, **self.pedido)
        if not r and (await self.bini()).get("album_name"):
            r = await self.com_album(url)
        return ler_ttml(r["ttml"], self.dur) if r else [], "[Better Lyrics](https://betterlyrics.org)"

    async def unison(self):
        r = await pegar(self.http, UNISON + "/lyrics", v=self.id) or await pegar(
            self.http, UNISON + "/lyrics", song=self.nome, artist=self.artista, duration=self.pedido["d"])
        d = (r or {}).get("data") or {}
        letra = {"ttml": ler_ttml, "lrc": ler_letra}.get(d.get("format"), lambda _: [])(d.get("lyrics") or "")
        credito = f"[Unison]({UNISON}/song/{quote(str(d.get('videoId') or self.id), safe='')})"
        quem = d.get("submitter") or {}
        if quem.get("displayName") and quem.get("keyId"):  # eles exigem o nome de quem enviou
            nome = re.sub(r"[\[\]()*_`~|<>\\\n]", "", quem["displayName"])[:40]
            credito += f", enviada por [{nome}]({UNISON}/curator/{quote(str(quem['keyId']), safe='')})"
        return letra, credito

    async def binilyrics(self):
        a = await self.bini()
        ttml = await pegar(self.http, a["lyricsUrl"]) if a and a.get("timing_type") != "none" else None
        return ler_ttml(ttml) if ttml else [], "[lrc.red](https://lrc.red)"

    async def qq(self):
        r = await self.com_album(BETTER + "/qq/getLyrics")
        return ler_qrc(r["lyrics"]) if r else [], "[QQ Music](https://y.qq.com)"

    async def lrclib(self):
        achadas = [a for a in await procurar_texto(self.http, f"{self.artista} {self.nome}") if a.get("syncedLyrics")]
        a = mais_proxima(achadas, self.dur) if achadas else {}
        certa = a and abs((a.get("duration") or 0) - self.dur) <= TOLERANCIA
        return ler_letra(a["syncedLyrics"]) if certa else [], "[LRCLIB](https://lrclib.net)"


async def procurar_texto(http, busca):
    return await pegar(http, "https://lrclib.net/api/search", q=busca[:200]) or []


async def sincronizada(musica):
    """([(segundo, linha)], crédito) do primeiro site que tiver; ([], "") se nenhum tem."""
    if musica["id"] in guardadas:
        return guardadas[musica["id"]]
    resultado, falhou = ([], ""), False
    async with sessao() as http:
        busca = Busca(http, musica)
        for site in (busca.better_lyrics, busca.unison, busca.binilyrics, busca.qq, busca.lrclib):
            try:
                letra, credito = await site()
            except Exception as e:  # um site fora do ar não impede os outros
                log.warning("letra de %s em %s: %r", musica["titulo"], site.__name__, e)
                falhou = True
                continue
            if any(linha for _, linha in letra) and letra[-1][0] <= musica["dur"] + TOLERANCIA:
                log.info("letra de %s: %s", musica["titulo"], site.__name__)
                resultado = letra, credito
                break
    if resultado[0] or not falhou:
        guardadas[musica["id"]] = resultado
        if len(guardadas) > 500:
            del guardadas[next(iter(guardadas))]
    return resultado
