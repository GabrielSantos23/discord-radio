"""Lista de cada servidor. A lista gira para sempre: depois da última música volta para a primeira."""
import random
import re
from bisect import bisect_right

DIAS = {
    "todos os dias": range(7), "de segunda a sexta": range(5), "sábado e domingo": (5, 6),
    "segunda": (0,), "terça": (1,), "quarta": (2,), "quinta": (3,), "sexta": (4,), "sábado": (5,), "domingo": (6,),
}


def adicionar(r, novas):
    """Coloca as novas logo depois da música atual."""
    r["lista"][r["pos"] + 1 : r["pos"] + 1] = novas


def avancar(r, passo=1):
    r["pos"] = (r["pos"] + passo) % len(r["lista"])


def remover(r, n):
    """Tira a música do índice n; se for a atual, a posição passa a apontar para a seguinte."""
    musica = r["lista"].pop(n)
    if n < r["pos"]:
        r["pos"] -= 1
    r["pos"] %= len(r["lista"])
    return musica


def limpar(r):
    """Deixa só a música atual; devolve a lista antiga."""
    antiga = r["lista"]
    r["lista"], r["pos"] = [antiga[r["pos"]]], 0
    return antiga


def restaurar(r, antiga):
    """Desfaz o limpar, mantendo no fim o que entrou depois dele."""
    atual = r["lista"][r["pos"]]
    r["lista"] = antiga + [m for m in r["lista"] if not any(m is velha for velha in antiga)]
    r["pos"] = next(n for n, m in enumerate(r["lista"]) if m is atual)


def mover(r, de, para):
    lista, atual = r["lista"], r["lista"][r["pos"]]
    lista.insert(para, lista.pop(de))
    r["pos"] = next(n for n, m in enumerate(lista) if m is atual)


def embaralhar(r):
    """A atual vai para o começo e o resto muda de ordem."""
    atual = r["lista"].pop(r["pos"])
    random.shuffle(r["lista"])
    r["lista"].insert(0, atual)
    r["pos"] = 0


def relogio(seg):
    h, resto = divmod(int(seg), 3600)
    m, s = divmod(resto, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def ler_tempo(texto):
    """'90', '1:30' ou '1:02:03' em segundos; None se não for um tempo."""
    partes = texto.strip().split(":")
    if len(partes) > 3 or not all(p.isascii() and p.isdigit() and len(p) < 6 for p in partes):
        return None
    seg = 0
    for p in partes:
        seg = seg * 60 + int(p)
    return seg


def ler_hora(texto):
    """'7', '7h', '7h30' ou '07:30' em '07:30'; None se não for uma hora."""
    achado = re.fullmatch(r"([0-9]{1,2})(?:h|[:h]([0-9]{2}))?", texto.strip().lower())
    if not achado:
        return None
    h, m = int(achado[1]), int(achado[2] or 0)
    return f"{h:02}:{m:02}" if h < 24 and m < 60 else None


def venceu(p, antes, agora):
    """O horário do programa passou entre as duas datas?"""
    h, m = map(int, p["hora"].split(":"))
    marcado = agora.replace(hour=h, minute=m, second=0, microsecond=0)
    return antes < marcado <= agora and agora.weekday() in DIAS[p["dias"]]


def ler_letra(lrc):
    """'[01:02.50] linha' em [(62.5, 'linha')], por ordem de tempo."""
    letra = []
    for tempos, texto in re.findall(r"^((?:\[\d+:\d+(?:\.\d+)?\])+)(.*)$", lrc, re.M):
        letra += [(int(m) * 60 + float(s), texto.strip()) for m, s in re.findall(r"\[(\d+):([\d.]+)\]", tempos)]
    return sorted(letra)


def linha_em(letra, seg):
    """Índice da linha cantada nesse segundo; -1 antes da primeira."""
    return bisect_right(letra, seg, key=lambda l: l[0]) - 1
