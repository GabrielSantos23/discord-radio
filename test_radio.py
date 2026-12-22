from datetime import datetime

from letras import artista_e_nome, ler_qrc, ler_ttml
from radio import (adicionar, avancar, embaralhar, ler_hora, ler_letra, ler_tempo, limpar, linha_em, mover, relogio, remover,
                   restaurar, venceu)


def atual(r):
    return r["lista"][r["pos"]]


r = {"lista": [], "pos": 0}
adicionar(r, ["a", "b", "c"])
assert r == {"lista": ["a", "b", "c"], "pos": 0}
adicionar(r, ["x"])
assert r["lista"] == ["a", "x", "b", "c"]
for esperado in ["x", "b", "c", "a"]:  # dá a volta
    avancar(r)
    assert atual(r) == esperado
avancar(r, -1)
assert atual(r) == "c"

assert remover(r, 0) == "a" and atual(r) == "c"  # antes da atual
assert remover(r, 2) == "c" and atual(r) == "x"  # a atual, que era a última
assert remover(r, 1) == "b" and atual(r) == "x"  # depois da atual

for de in range(4):
    for para in range(4):
        r = {"lista": list("abcd"), "pos": 1}
        mover(r, de, para)
        assert atual(r) == "b" and r["lista"][para] == "abcd"[de]

r = {"lista": list("abcdef"), "pos": 3}
embaralhar(r)
assert r["pos"] == 0 and atual(r) == "d" and sorted(r["lista"]) == list("abcdef")

assert [ler_tempo(t) for t in ("90", "1:30", "1:02:03", "", "abc", "1:", "-5", "1:2:3:4")] == [
    90, 90, 3723, None, None, None, None, None]
assert relogio(90) == "1:30" and relogio(3723.9) == "1:02:03"

assert [ler_hora(t) for t in ("7", "7h", "7h30", "07:30", "23:59", "24:00", "7:60", "7:", "x", "")] == [
    "07:00", "07:00", "07:30", "07:30", "23:59", None, None, None, None, None]

ter = lambda h, m, s: datetime(2026, 12, 22, h, m, s)  # uma terça
p = {"hora": "07:30", "dias": "todos os dias"}
assert venceu(p, ter(7, 29, 58), ter(7, 30, 3)) and not venceu(p, ter(7, 30, 3), ter(7, 30, 8))
assert venceu(p | {"dias": "terça"}, ter(7, 29, 58), ter(7, 30, 0))
assert not venceu(p | {"dias": "sábado e domingo"}, ter(7, 29, 58), ter(7, 30, 0))
assert venceu({"hora": "00:00", "dias": "terça"}, datetime(2026, 12, 21, 23, 59, 58), ter(0, 0, 3))  # vira o dia

letra = ler_letra("[ar: x]\n[00:10.50] a\n[00:20.00][01:00.00] refrão\n[00:30]\nsem tempo")
assert letra == [(10.5, "a"), (20, "refrão"), (30, ""), (60, "refrão")]
assert [linha_em(letra, s) for s in (0, 10.5, 25, 99)] == [-1, 0, 1, 3]

r = {"lista": list("abc"), "pos": 1}
antiga = limpar(r)
assert r == {"lista": ["b"], "pos": 0} and antiga == list("abc")
adicionar(r, ["x"])
avancar(r)
restaurar(r, antiga)
assert r["lista"] == list("abcx") and atual(r) == "x"

ttml = """<tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttm="http://www.w3.org/ns/ttml#metadata"><body dur="4:03.8"><div>
<p begin="18.2" end="20.1"><span begin="18.2">in</span> <span begin="19">the</span> <span ttm:role="x-bg"><span>(oh)</span></span></p>
<p begin="1:30.5" end="1:31"><span>good</span><span>bye</span></p></div></body></tt>"""
assert ler_ttml(ttml, 244) == [(18.2, "in the"), (20.1, ""), (90.5, "goodbye")]
assert ler_ttml(ttml, 300) == [] and ler_ttml('<tt xmlns="http://www.w3.org/ns/ttml"><body><p>a</p></body></tt>') == []
qrc = """<QrcInfos><Lyric_1 LyricType="1" LyricContent="[ti:W]
[5767,324]Wanderlust - (5767,109)The Weeknd(5982,109)
[6091,2858]Lyrics (6091,125)by：(6216,117)X(6333,120)
[12765,752]The Weeknd：(13252,265)
[13000,90]&quot;Oi&quot; (13000,10)você(13010,80)
"/></QrcInfos>"""
assert ler_qrc(qrc) == [(13, '"Oi" você')]
for titulo, autor, esperado in (
    ("goosebumps", "Travis Scott", ("Travis Scott", "goosebumps")),
    ("Drip Too Hard", "Lil Baby Official ", ("Lil Baby", "Drip Too Hard")),
    ("Venom (Music From X)", "EminemMusic", ("Eminem", "Venom")),
    ("2 Chainz - 4 AM ft. Travis Scott (Official Music Video)", "2 Chainz", ("2 Chainz", "4 AM")),
    ("More Than This", "Roxy Music", ("Roxy Music", "More Than This")),
):
    assert artista_e_nome({"titulo": titulo, "autor": autor}) == esperado
print("ok")
