# Recuperação do Ambient

Procedimentos para quando o serviço não inicia, falha ou a interface não responde.
Nada aqui exige `sudo`.

## 1. Ver o estado real

```bash
systemctl --user status ambient.service
systemctl --user is-enabled ambient.service     # enabled | disabled
systemctl --user is-active ambient.service      # active | inactive | failed
python3 main.py service status
python3 main.py doctor
journalctl --user -u ambient.service -n 80 --no-pager
```

## 2. Interface não abre, mas o processo existe

```bash
curl -s http://127.0.0.1:8765/api/state | head -c 400
ss -ltnp | grep 8765
```

- Porta ocupada por outro programa: mude `[api] port` em `~/.config/ambient/config.toml`
  (ou `python3 main.py run --port 9000`).
- Processo respondendo mas sem interface: o HTML é servido pelo próprio daemon; recarregue
  `http://127.0.0.1:8765`. Se o JSON responde e o HTML não, veja
  `journalctl --user -u ambient.service` — provável arquivo de interface ausente.

## 3. Serviço em `failed`

```bash
journalctl --user -u ambient.service -n 120 --no-pager
systemctl --user reset-failed ambient.service
systemctl --user restart ambient.service
```

Causas comuns:

| Sintoma no journal | Causa | Correção |
|---|---|---|
| `No such file or directory` em `ExecStart` | Python ou repositório mudou de lugar | `python3 main.py service enable` regrava a unidade com caminhos absolutos novos |
| `outra instância já está em execução` | daemon manual rodando no mesmo banco | pare a outra instância (`systemctl --user stop ambient` ou `kill <pid>`) |
| `Address already in use` | outra instância/porta ocupada | pare a outra instância ou mude a porta |
| backend `poll` em vez de `socket` | variáveis do Hyprland ausentes no `systemd --user` | `systemctl --user import-environment HYPRLAND_INSTANCE_SIGNATURE WAYLAND_DISPLAY XDG_RUNTIME_DIR` e reinicie o serviço |

## 4. Reativar do zero (sem perder dados)

```bash
systemctl --user disable --now ambient.service
rm ~/.config/systemd/user/ambient.service      # opcional: só a unidade
python3 main.py service enable                 # regrava, habilita e inicia
systemctl --user is-enabled ambient.service    # deve responder "enabled"
```

Bancos, memórias, padrões, workspaces e configuração ficam em
`~/.local/share/ambient/` e `~/.config/ambient/` — nada disso é removido por
`disable`. Para apagar dados de propósito: `python3 main.py forget --all` e, se quiser,
remova os arquivos `.db` com o serviço parado.

## 5. Desligar tudo sem perder nada

```bash
python3 main.py service disable --stop     # sem autostart e parado
rm ~/.local/state/ambient/onboarding.json  # opcional: reexibe a configuração inicial
```

## 5.1. Toggles estranhos depois de um teste

Os interruptores da interface (monitoramento, silêncio, proatividade, presença, idle,
fontes semânticas, ASK e frequência) ficam em `~/.local/state/ambient/settings.json` e são
sobrepostos ao `config.toml` na inicialização. Se um toggle ficou em estado indesejado:

```bash
systemctl --user stop ambient.service
mv ~/.local/state/ambient/settings.json ~/.local/state/ambient/settings.json.bak
systemctl --user start ambient.service
```

Isso volta aos valores do `config.toml` e **não** apaga memórias, respostas, preferências,
padrões nem workspaces. Se o arquivo estiver corrompido, o Ambient já ignora o conteúdo e
registra um aviso no journal; o `mv` serve para limpar o estado de vez.

## 6. Voltar a rodar sem systemd

```bash
cd <repo>
python3 main.py run          # autostart continua desligado
python3 main.py once --seconds 10   # inspeção pontual
```

Se o daemon tiver sido encerrado de forma abrupta, o `flock` em
`~/.local/state/ambient/ambient.pid` é liberado pelo kernel automaticamente; nunca remova
esse arquivo à mão com o processo vivo.
