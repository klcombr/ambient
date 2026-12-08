# Ambient

Camada de inteligência contextual que roda localmente no Linux. O Ambient observa
(através do IPC documentado do Hyprland) qual janela está em foco, interpreta o que
está acontecendo, mantém uma memória enxuta e só intervém quando há algo realmente
útil — sempre com confiança explícita e ações sob autorização.

Não é um chatbot, não é um launcher com LLM e não executa comandos arbitrários.

- 100% Python 3.11+ (nenhuma dependência externa obrigatória).
- ~31 MB de RSS e CPU praticamente ociosa em repouso.
- Núcleo local: provedor de IA é opcional.
- Interface web local minimalista, sem Electron.

## Estado atual (v0.4)

| Capacidade | Estado |
|---|---|
| Captura de janela ativa via Hyprland (`hyprctl` + `.socket2.sock`) | funcional |
| Eventos, sessões de foco e trocas de janela | funcional |
| Interpretação de contexto com evidências e confiança | funcional (regras) |
| Memória SQLite com TTL, dedupe, busca, edição/exclusão | funcional |
| Decisões IGNORE / SUGGEST / ASK / ACT | funcional (IGNORE, SUGGEST; ASK reservado) |
| Proatividade com debounce, cooldown, orçamento, dedupe e silêncio | funcional |
| Ações com risco e confirmação (`notify`, `clipboard_copy`, `open_url`, `append_note`, `restore_workspace`) | funcional |
| Provedor OpenAI-compatible opcional (Ollama, llama.cpp, LM Studio…) | funcional, desativado por padrão |
| **Activity Patterns** (sequências, horários, evidência em dias distintos) | funcional |
| **Intent Prediction** com confiança e limiar conservador | funcional |
| **Smart Suggestions** com feedback aceito/rejeitado | funcional |
| **Contextual Workspaces** (salvar/restaurar janelas por contexto) | funcional |
| **Capability Discovery** (manifestos TOML + permissões) | funcional |
| **Ambient Presence** (notificação discreta substituível) | funcional, desligada por padrão |
| **Semantic Context Engine** (atividade, intenção, projeto, tecnologias, confiança, evidências) | funcional (determinístico/local) |
| **Context Graph** (projeto → tecnologia → app → atividade, SQLite) | funcional |
| **Semantic Memory** (projetos/tecnologias com recuperação e explicação) | funcional |
| **Semantic Suggestions** (retomada de projeto, referência associada) | funcional |
| **Idle Detection** (logind + fallback de compositor, pausa real de sessão) | funcional |
| **System Integration** (systemd --user: iniciar/parar/reiniciar/ativar/desativar/logs) | funcional, verificado no Hyprland real |
| **Interactive ASK** (perguntas contextuais com faixa de confiança, cooldown e expiração) | funcional |
| **Preference Learning** (resposta isolada ≠ preferência; confirmação, contradição, edição e exclusão) | funcional |
| **Suggestion Intelligence** (taxa de aceitação por chave e por família, rejeições, preferências) | funcional |
| **Toggles persistentes** (`~/.local/state/ambient/settings.json` sobrevive a reinício/crash) | funcional |
| **Primeira execução** (onboarding sem forçar autostart) | funcional |
| Interface local (contexto, semântica, grafo, fontes, inatividade, sistema, interação, memórias) | funcional |
| Multi-compositor (GNOME/KDE) | não implementado |

## Requisitos

- Linux com Python 3.11+ (testado em CachyOS/Arch com Python 3.14).
- Hyprland 0.4x+ (usa `hyprctl` e o socket de eventos oficial).
- Opcional: `notify-send`, `wl-copy` (ações), `xdg-open` (abrir URLs).

Não instala nada: `sqlite3`, `tomllib`, `http.server`, `urllib` são da biblioteca padrão.

## Executar

```bash
cd <repo>
python3 -m unittest discover -s tests -t .   # 199 testes
python3 main.py                               # daemon + interface em http://127.0.0.1:8765
python3 main.py run --port 9000 --verbose     # porta alternativa / log de eventos
python3 main.py doctor                        # diagnóstico real do ambiente e do serviço
```

Serviço de usuário (sem root, sem terminal no dia a dia):

```bash
python3 main.py service status                # estado real do systemd --user
python3 main.py service enable                # instala + habilita + inicia
python3 main.py service enable --no-start     # só habilita no login
python3 main.py service start|stop|restart
python3 main.py service disable [--stop]      # não apaga dados nem configurações
python3 main.py service logs --lines 60       # journalctl --user -u ambient.service
```

A interface abre em `http://127.0.0.1:8765`. Para verificar sem interface:

```bash
python3 main.py once --seconds 10             # observa 10s com Hyprland real e imprime o estado
python3 main.py once --demo --seconds 28      # fonte simulada (não precisa de Hyprland)
python3 main.py status                        # consulta o daemon em execução
python3 main.py memories "coding"             # busca memórias
python3 main.py forget 3                      # apaga a memória #3
python3 main.py forget --all --kind observation
python3 main.py patterns                      # padrões aprendidos + feedback
python3 main.py workspaces --save estudo       # salva as janelas abertas agora
python3 main.py workspaces                    # lista workspaces
python3 main.py tools                         # ferramentas, parâmetros e riscos
python3 main.py idle                          # estado da detecção de ausência
python3 main.py semantic                      # contexto semântico, fontes e grafo
python3 main.py interaction                   # perguntas pendentes + preferências aprendidas
```

### Demonstração do fluxo completo (sem Hyprland)

```bash
python3 main.py once --demo --seconds 28
```

A sequência simulada (leitura → anotações → editor → terminal → documentação → editor)
produz: contexto `study`, depois `coding`, e por fim uma sugestão
“Guardar a referência que você acabou de consultar?” com uma ação `append_note`
**pendente de aprovação**.

## Camadas de autonomia

### 1. Activity Patterns

Cada mudança de contexto vira uma **amostra** (`app`, `categoria`, horário, dia). O motor
minera duas famílias de padrões a partir do SQLite:

- **sequência** — `depois de code, você costuma usar kitty`;
- **temporal** — `zathura costuma aparecer entre 08-10h`.

Um padrão só é marcado como **confiável** com ≥ 3 dias distintos, ≥ 3 ocorrências e
consistência (dias/ocorrências) ≥ 0,35. Rajada de uma única noite é coincidência e não
aparece. Amostras são podadas (21 dias / 4.000 linhas). Títulos nunca são gravados.

### 2. Intent Prediction

Previsões derivam apenas de padrões confiáveis, com bônus quando o horário atual coincide
(±1h). Cada previsão tem `confidence`, `rationale` e `already_open`; abaixo de 0,6 é
descartada. Previsão nunca executa nada — só pode virar sugestão após 5 min de contexto
estável e confiança ≥ 0,7.

### 3. Smart Suggestions e feedback

Sugestões de padrão usam `source = "pattern"`. Dispensar uma sugestão conta como
**rejeição**; aprovar a ação associada conta como **aceitação**. Com 2 rejeições e mais
rejeições que aceitações, aquela chave deixa de ser proposta (contador `feedback` em
`proactive.suppressed`). Dedupe, cooldown e orçamento/hora continuam valendo por cima.

### 4. Contextual Workspaces

Um workspace é um conjunto nomeado de janelas associado a uma categoria de contexto
(`estudo`, `coding`…). Salve as janelas atuais pela UI ou por
`python3 main.py workspaces --save <nome>`. Quando o mesmo contexto volta e parte do
conjunto está ausente, o Ambient sugere restaurar; a restauração é uma ferramenta de
**risco médio** que só **foca janelas já abertas** (nunca inicia processos) e exige
aprovação explícita.

### 5. Capability Discovery

Capacidades externas são manifestos TOML em `~/.config/ambient/capabilities/`. O loader
valida nome, risco, schema de parâmetros e **permissões** antes de importar qualquer
código; ferramentas duplicadas são recusadas e o recarregamento remove as anteriores.
Exemplo pronto em [`examples/capabilities/`](examples/capabilities/README.md).

### 6. Ambient Presence

Notificações de sugestão em uma única linha de baixa urgência, com
`string:x-canonical-private-synchronous` para **substituir** a anterior (sem pilha),
intervalo mínimo próprio (2 min) e desligada por padrão. Alternar pela UI (`Presença`) ou
`POST /api/presence {"enabled": true}`.

### 7. Semantic Context Engine

Fontes independentes, cada uma ligável/desligável na UI (*Fontes de dados*):

| Fonte | O que lê | Nunca faz |
|---|---|---|
| `window` | app ativo, título (em memória), categoria inferida | persistir títulos |
| `project` | nome, manifestos, branch git, título do README, TODO.md **dos diretórios autorizados** | ler código/documentos, sair de `project_roots` |
| `document` | nome e extensão que já aparecem no título | abrir o arquivo |
| `browser` | tópico da página a partir do título | inventar/persistir domínio, ler histórico |
| `explicit` | texto, projeto, arquivo ou URL que **você** compartilha | enviar para fora |

O interpretador combina os fatos com peso e só descreve quando há evidência suficiente
(caso contrário devolve “sem evidência suficiente”). Fatos e inferências são listados
separadamente, com `confidence`, `source_types` e `evidence`. Sem LLM por padrão:
`semantic.allow_llm = false`; o sistema inteiro funciona offline.

Compartilhar contexto (UI ou API):

```bash
curl -X POST http://127.0.0.1:8765/api/semantic/share \
  -H 'Content-Type: application/json' -d '{"kind":"project","name":"Ambient"}'
# kind: text | project | url | file ; arquivos são lidos até semantic.max_file_bytes
```

**Context Graph** (`graph_nodes`/`graph_edges` no mesmo SQLite) conecta projeto →
tecnologia → app → atividade, com peso e última atualização. Ele responde “por que o Ambient
acha isso?” via `GET /api/semantic/graph`.

**Semantic Memory** grava apenas `projeto + tecnologias + atividade` (sem títulos) e permite
“Encontrei o contexto anterior deste projeto” após dias de ausência.

### 8. Idle Detection

- Fonte primária: `loginctl show-session -p IdleHint` (verdade de sessão; fica `yes` com
  `hypridle`/`swayidle` ativo).
- Fallback: sonda de compositor (`hyprctl cursorpos` + janela ativa/título). Heurística
  explícita — nunca lê eventos de teclado.
- Ao ficar ausente: fecha a fatia de uso/contexto, **não** amostra padrões e **não** sugere.
- Ao voltar: os cronômetros reiniciam, então o tempo ausente nunca entra na sessão.
- Configurável em `[idle]` (limite em segundos, fonte, intervalo) e na UI.

### 9. System Integration

Unidade `ambient.service` em `~/.config/systemd/user/`, com `ExecStart` absoluto,
`WorkingDirectory`, `Restart=on-failure`, `PartOf`/`Wants`/`WantedBy=graphical-session.target`,
`KillSignal=SIGTERM` (encerramento limpo do SQLite) e `MemoryHigh=512M`.

- **Nada é habilitado sem a sua escolha** (onboarding começa com autostart desligado).
- `enable` só é considerado concluído se `systemctl --user is-enabled` responder `enabled`.
- `disable` mantém a unidade, o banco, memórias e configurações.
- Instância duplicada é recusada por `flock` em `~/.local/state/ambient/ambient.pid`.
- O ambiente gráfico chega ao serviço porque o UWSM importa `HYPRLAND_INSTANCE_SIGNATURE`
  e `WAYLAND_DISPLAY` para o `systemd --user`; o `doctor` avisa quando isso não acontece.

### 10. Interactive ASK

Quando a leitura do contexto fica **na faixa intermediária** (`interaction.min_confidence`
a `interaction.max_confidence`, padrão 0,42–0,68), o Ambient pode fazer uma pergunta curta em
vez de adivinhar ou agir:

- “Neste momento você está estudando ou desenvolvendo?” (só quando as evidências se dividem);
- “Continuo considerando que você está desenvolvendo software?”;
- “Esse projeto ainda é o ‘X’?”;
- “Quer associar esta referência a ‘X’?”;
- “Você pretende continuar isso depois?” (ao voltar de uma ausência).

Antes de perguntar, o motor verifica: resposta já confirmada (não pergunta de novo), pergunta
repetida nas últimas semanas, duas dispensa da mesma pergunta, cooldown (20 min), orçamento
(2/hora), limite de pendentes, horário silencioso e tempo mínimo de assentamento. Pergunta
nunca bloqueia nada: fica listada, expira sozinha (15 min) e pode ser ignorada na UI. Desligar
ASK ou mudar a frequência persiste após reiniciar.

### 11. Preference Learning

Toda resposta vira uma linha em `interaction_answers` e o agregado por chave em
`learned_preferences`:

| Situação | Status |
|---|---|
| 1 resposta | `inferred`, TTL de 14 dias — nunca uma preferência permanente |
| 2 respostas consistentes em dias distintos (ou 3 no total) | `confirmed`, sem TTL |
| respostas divergentes | `contested`, confiança reduzida — o sistema não escolhe um lado |

Preferências confirmadas são as **únicas** que alimentam o interpretador semântico (como
fato inferido, com fonte `preference`) e o escore de sugestões. Tudo pode ser editado ou
excluído na seção *Interação*; excluir não mexe em memórias nem em configurações.

### 12. Suggestion Intelligence

O escore de uma sugestão combina confiança contextual, taxa de aceitação da chave exata e da
família (prefixo antes de `:`), pressão de rejeição, familiaridade e preferências confirmadas
(ex.: recusar associação de referências). Sugestões abaixo do piso (`0.35`) são suprimidas e
contabilizadas em `proactive.suppressed.priority`; as aceitas ganham prioridade nas próximas
ocorrências. Nada disso cria sugestões: os gates da v0.2 continuam no comando.

### API de leitura

`GET /api/patterns` · `/api/predictions` · `/api/workspaces` · `/api/capabilities`
· `/api/semantic` · `/api/semantic/graph` · `/api/sources` · `/api/idle` · `/api/interaction`
· `/api/system` · `/api/system/logs` · `/api/doctor` · `/api/onboarding`
(e `POST /api/workspaces`, `/api/workspaces/{id}/restore`, `/api/capabilities/reload`,
`/api/semantic/share`, `/api/sources/{name}`, `/api/idle`, `/api/interaction`,
`/api/questions/{id}/answer|dismiss`, `/api/system/{start|stop|restart|enable|disable|install}`,
`/api/onboarding`; `PATCH`/`DELETE /api/preferences/{id}`).

## Configuração

Padrões em `config/ambient.toml`; para personalizar:

```bash
mkdir -p ~/.config/ambient
cp config/ambient.toml ~/.config/ambient/config.toml
```

Pontos principais:

```toml
[monitor]
backend = "auto"            # auto | socket | poll | demo
ignore_classes = ["hyprlock", "swaylock", "grim", "slurp", "ambient"]

[proactive]
debounce_seconds = 8.0
cooldown_seconds = 900.0
max_suggestions_per_hour = 3
min_confidence = 0.55
quiet_hours = []            # ex.: [23, 24]

[intelligence]
provider = "local"          # local | openai
base_url = "http://127.0.0.1:11434/v1"
model = "llama3.2"
allow_remote = false        # precisa ser true para qualquer chamada de rede

[patterns]
min_support_days = 3        # evidência em dias distintos
min_occurrences = 3
retention_days = 21

[presence]
enabled = false

[idle]
enabled = true
source = "auto"             # auto | logind | heuristic | off
idle_after_seconds = 300

[system]
manage = true               # permite escrever/habilitar a unidade systemd --user
unit_name = "ambient.service"

[semantic]
project_roots = ["~/Projetos", "~/Projects", "~/dev", "~/src"]   # únicos diretórios inspecionados
min_confidence = 0.45
allow_llm = false

[interaction]
enabled = true
questions_per_hour = 2
cooldown_seconds = 1200     # 20 min entre perguntas
question_ttl_seconds = 900
min_confidence = 0.42       # faixa intermediária: perguntar em vez de agir
max_confidence = 0.68
repeat_after_seconds = 604800
learn_min_answers = 2       # 1 resposta nunca vira preferência confirmada
learn_min_days = 2

[actions]
enabled = ["notify", "clipboard_copy", "open_url", "append_note", "restore_workspace"]
confirm_risk = ["medium", "high"]
allow_commands = false
granted_permissions = ["desktop.notify", "desktop.clipboard", "desktop.open_url", "filesystem.notes", "hyprland.focus"]
```

### Usar um modelo local/remoto

1. Suba um servidor OpenAI-compatible (ex.: `ollama serve`, llama.cpp server, LM Studio).
2. Em `~/.config/ambient/config.toml`:

```toml
[intelligence]
provider = "openai"
base_url = "http://127.0.0.1:11434/v1"
model = "llama3.2"
allow_remote = true
```

3. Se o endpoint exigir chave, exporte `AMBIENT_API_KEY` (o valor nunca é gravado nem exibido).

O chat funciona sem nenhum modelo (modo local, respostas ancoradas em contexto e
memórias). O modelo é usado apenas em conversa/explicação — decisões proativas continuam
determinísticas e locais.

## Privacidade

- Só lê o **IPC do Hyprland**: classe do app, título da janela, workspace, PID.
- **Não** captura teclado, **não** grava a tela.
- Títulos de janela são usados para inferir contexto e **não** são persistidos.
- Memórias guardam app, categoria, duração, confiança e inferência — nunca conteúdo de documentos.
- Nenhum envio de dados sem `allow_remote = true`.
- Respostas e preferências ficam no SQLite local; cada dado tem `excluir` na seção Interação.
- O conteúdo de uma pergunta é derivado do contexto (categoria, projeto, referência já visível),
  nunca de teclado, tela ou histórico de navegação.
- Tudo é visível e apagável na interface (`Apagar observações`, `excluir`).
- `Pausar monitoramento` interrompe a coleta imediatamente.
- Detalhes em [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#privacidade).

## Estrutura

```
ambient/
├── events.py              # barramento de eventos + nomes canônicos
├── models.py              # contratos entre módulos (dataclasses)
├── config.py              # TOML + padrões
├── context/engine.py      # estado de foco, sessões, coordenação
├── interpreter/engine.py  # fatos -> contexto com confiança/evidências
├── memory/                # SQLite (store) + política de memória (engine)
├── patterns/              # mineração de sequências/horários, workspaces, feedback
├── intelligence/          # decisões, previsão de intenção e provedores
├── proactive/engine.py    # debounce, cooldown, orçamento, dedupe, feedback
├── actions/               # ferramentas, validação, política, capability discovery
├── presence.py            # notificação discreta (notify-send)
├── semantic/              # fontes, interpretador, grafo de contexto, memória semântica
├── interaction/           # perguntas (ASK), respostas e preferências aprendidas
├── system/                # idle, service_manager (systemd --user), settings, diagnostics, lock, onboarding
├── integrations/hyprland.py, desktop.py
├── interface/web/         # UI (HTML/CSS/JS puro)
├── api.py                 # HTTP local + estáticos
├── runtime.py             # fiação única de todas as dependências
└── cli.py                 # comandos
config/ambient.toml
examples/capabilities/     # manifesto + handler de exemplo
tests/                     # 199 testes (unittest)
main.py
```

## Limitações conhecidas

- Apenas Hyprland (Wayland). Não há backend para GNOME/KDE/X11 ainda.
- **Idle**: sem `hypridle`/`swayidle` o `IdleHint` do logind fica sempre `no`; nesse caso o
  fallback observa cursor/foco/título. Digitar sem mexer o mouse e sem mudar de título por
  mais de `idle_after_seconds` pode ser lido como ausência — ajuste o limite em `[idle]`.
- **Semântica**: projeto é reconhecido por nome no título casado com as raízes autorizadas
  (`semantic.project_roots`); projetos fora dessas raízes não são descobertos. Intenção é
  inferida por palavras-chave e categoria — não é compreensão de código.
- Padrões precisam de dias de uso real; em uma instalação nova a seção aparece vazia — isso é
  o comportamento correto, não um defeito.
- Previsão cobre sequência/horário de **apps**; ainda não infere arquivos, issues ou projetos.
- Capabilities externas exigem que o módulo do handler esteja em `PYTHONPATH` (não há
  sandbox de importação); as permissões e o schema são validados antes do import.
- `restore_workspace` só foca janelas já abertas; não inicia aplicativos.
- Presença usa `notify-send` (sem botões de ação no corpo da notificação).
- **ASK** só pergunta na faixa intermediária e com contexto assentado; em uma instalação nova
  ele pode ficar dias em silêncio — esse é o comportamento esperado, não um defeito.
- Preferências `inferred` expiram em 14 dias; `contested` permanece visível até você editar ou
  excluir (não é promovida a confirmada).
- Toggles da UI ficam em `~/.local/state/ambient/settings.json`; apagar esse arquivo volta aos
  valores do `config.toml` sem tocar em memórias ou banco.
- Iniciar/parar pelo painel exige que o daemon esteja no ar; parar o serviço derruba a própria
  interface (a CLI `ambient service start` continua funcionando sem daemon).
- Sem empacotamento (AUR/PKGBUILD); a unidade systemd é gerada pela própria aplicação.

## Recuperação

Se o serviço falhar ou não iniciar: [docs/RECOVERY.md](docs/RECOVERY.md).

## Próxima tarefa prioritária

Ver [TODO.md](TODO.md). Próximo passo: ações na própria pergunta (notificação com botões) e
avaliação de calibração do aprendizado com dados reais de uso.

## Licença

Sem licença definida nesta sessão — decida antes de distribuir.
