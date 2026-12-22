# discord-radio

Bot do Discord que toca música do YouTube 24 horas por dia, com letra ao vivo, horários programados e controle por botões. A fila gira sem parar e continua de onde estava depois de um reinício.

## O que ele faz

- **Som sem perda extra:** o Opus do YouTube passa sem recodificar. Só há recodificação, a 256 kbps, quando você muda o volume ou liga um efeito.
- **Cartão com botões:** mostra a música atual, a próxima e a letra, e se atualiza sozinho.
- **Letra ao vivo:** a linha cantada aparece em destaque. Vem do primeiro que tiver, nesta ordem: Better Lyrics, Unison, BiniLyrics (lrc.red), QQ Music e LRCLIB.
- **Horários programados:** por exemplo, lofi todo dia às 7:30.
- **Segue você:** quem controla o bot de outro canal de voz leva o bot junto, e a música continua do mesmo ponto.
- **Vários servidores:** cada um tem a própria fila, playlists e horários.

## Comandos

| Comando | O que faz |
|---|---|
| `/tocar` | Toca um link do YouTube (vídeo, playlist ou live) ou busca pelo nome |
| `/buscar` | Mostra 10 resultados para escolher |
| `/tocando` | Abre o cartão da música atual |
| `/pular`, `/voltar`, `/ir` | Muda de música |
| `/pausar`, `/continuar`, `/tempo` | Pausa, continua ou vai para um ponto da música |
| `/fila`, `/mover`, `/remover`, `/limpar`, `/embaralhar` | Mostra e organiza a fila |
| `/repetir` | Repete a lista toda ou só a música atual |
| `/automatico` | No fim da lista, adiciona músicas parecidas |
| `/volume`, `/efeito` | Volume e efeitos: grave, nightcore, lento, 8D, karaokê e volume nivelado |
| `/letra` | Mostra a letra completa |
| `/playlist salvar`, `tocar`, `ver`, `apagar` | Playlists do servidor |
| `/programar criar`, `ver`, `apagar` | Músicas em horários marcados |
| `/parar` | Sai da call e guarda a lista |
| `/ajuda` | Mostra todos os comandos |

Qualquer pessoa do servidor pode usar todos os comandos. Para limitar, use Configurações do servidor > Integrações.

## Como rodar

Você precisa de Python 3.13 (a versão em que o bot foi testado), [ffmpeg](https://ffmpeg.org/) no `PATH` e um bot criado no [Discord Developer Portal](https://discord.com/developers/applications). Nenhuma intent privilegiada é necessária.

```bash
git clone https://github.com/GabrielSantos23/discord-radio.git
cd discord-radio
python3 -m venv venv
venv/bin/pip install -r requirements.txt
DISCORD_TOKEN="token do seu bot" venv/bin/python bot.py
```

No Windows, use `venv\Scripts\pip` e `venv\Scripts\python`, e defina o token antes com `$env:DISCORD_TOKEN = "token do seu bot"`.

Ao iniciar, o log mostra o link de convite já com as permissões certas. Depois, entre em um canal de voz e use `/tocar`.

O token dá controle total do bot: não coloque no código nem em um commit.

### Bom saber

- O `/programar` usa o horário de Brasília. Para mudar, troque `FUSO` em `bot.py`.
- As músicas baixadas ficam em `cache/`, até 2 GB. As usadas há mais tempo saem primeiro.
- O estado fica em `radios.json` e `extras.json`, na pasta do bot.
- Depois de várias falhas seguidas, o bot atualiza o yt-dlp sozinho, porque mudanças no YouTube costumam quebrar versões antigas.
- O `davey` está fixado abaixo da 0.2, que deixa o bot mudo com o discord.py 2.7.1 ([detalhes](https://github.com/Rapptz/discord.py/issues/10548)).

## Código

| Arquivo | O que tem |
|---|---|
| `bot.py` | YouTube, player, cartão e comandos |
| `radio.py` | Regras da fila e dos horários |
| `letras.py` | Busca e leitura das letras |
| `test_radio.py` | Testes: `python test_radio.py` |

## Letras e conteúdo

O bot usa só as APIs públicas dos sites de letra e mostra o crédito com link no cartão. Mantenha esse crédito, porque o Unison e o lrc.red exigem. O [Unison](https://github.com/better-lyrics/unison) não pode ser usado por empresas.

Músicas e letras pertencem aos seus donos. Quem hospeda o bot é responsável por seguir os termos do YouTube e dos outros serviços.
