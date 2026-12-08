# Arquitetura do Ambient

## Objetivo

Compreender o ambiente de trabalho com o mínimo de dados, transformar observações em
contexto com confiança explícita, lembrar apenas o necessário e agir somente sob política.
O sistema deve saber **não fazer nada** — e isso é o comportamento padrão.

## Fluxo

```
Hyprland IPC (.socket2.sock + hyprctl)
        │  Snapshot(window, clients, workspace)
        ▼
ContextEngine ──active_window_changed / application_opened / observation_recorded──► EventBus
        │ state()
        ▼
ContextInterpreter ──context_changed {category, confidence, evidence}──► EventBus
        │
        ├──► MemoryEngine (observações agregadas, inferências com TTL)
        │
        └──► ProactiveEngine (debounce → gates → IntelligenceEngine.decide)
                    │
                    ├─ IGNORE  → nada acontece
                    └─ SUGGEST → Suggestion (+ ActionRequest quando aplicável)
                                        │
                                        ▼
                              ActionEngine (validação → política → confirmação → execução)
```

A interface consome um read model (`AmbientRuntime.state()`) via HTTP local. Nenhum
módulo de núcleo importa `api`, `interface` ou `cli`.

## Camada de aprendizagem (v0.2)

```
context_changed ──► PatternEngine.record_context  (amostra: app, categoria, hora, dia)
                            │
                            ▼  mineração (cache 60 s)
                      patterns(): sequência | temporal | contexto
                            │
              ┌─────────────┴──────────────┐
              ▼                            ▼
      IntentPredictor              IntelligenceEngine rules
      (confiança, ±1h)             predict / workspace_restore
              │                            │
              └────────────► ProactiveEngine ──► Suggestion
                                     │
                         aceitar (ação) / dispensar
                                     ▼
                          suggestion_feedback (accepted/rejected)
```

### Por que não "mais um LLM"

Padrões são estatística local sobre eventos reais. O provedor remoto continua restrito a
chat; nenhuma sugestão proativa depende de rede ou de julgamento de modelo.

### Critério de confiança

- sequência: `0,4 + 0,2·min(dias,5)/5 + 0,2·min(ocorrências,10)/10 + 0,1·share_horário`,
  exigindo `dias ≥ 3`, `ocorrências ≥ 3` e `dias/ocorrências ≥ 0,35`;
- temporal: bucket de 2 h com `share ≥ 0,6` em ≥ 3 dias distintos;
- previsão: somente padrões `reliable` ≥ 0,6, com bônus de 0,05 quando o horário bate;
- sugestão: previsão precisa de ≥ 0,7 e 5 min de contexto estável.

### Feedback

Aprovar a ação de uma sugestão grava `accepted`; dispensar grava `rejected`. Repetição
bloqueada após 2 rejeições sem aceitação. O feedback é consultado **antes** de publicar,
então sugestões rejeitadas não voltam em loop.

## Workspaces contextuais

`workspaces(id, name, category, apps, uses)` no mesmo SQLite. Restaurar = focar janelas
existentes via `hyprctl dispatch focuswindow class:^(?i)app$`; apps ausentes são apenas
reportados. Nunca inicia processos, nunca fecha janelas. Risco médio + confirmação.

## Capability Discovery

Manifestos TOML em `~/.config/ambient/capabilities/*.toml`:

1. parser falha → capacidade ignorada com motivo (não derruba o daemon);
2. `permissions` do manifesto ⊆ `actions.granted_permissions`, senão nem importa;
3. handler `modulo:funcao` importado via `importlib`, validado como callable;
4. schema de parâmetros e risco são convertidos para `Tool`;
5. nome duplicado aborta a capacidade inteira (rollback das ferramentas já registradas);
6. `reload` remove todas as ferramentas da geração anterior antes de recarregar.

Toda ferramenta (interna ou externa) passa por `ActionEngine.policy_for`: enabled →
permissões → confirmação por risco.

## Presença

`PresenceNotifier` assina `suggestion_created`. Envia no máximo 1 notificação a cada 2 min,
usando `-h string:x-canonical-private-synchronous:ambient` para substituir a anterior.
Desligada por padrão; alternável na UI/API. Não é um canal separado de decisão: se o
ProactiveEngine não publicar, a presença não existe.

## Regras de dependência

```
integrations ─► context ─► interpreter ─► memory
                                   │
                                   ├────► patterns ─► intelligence ─► proactive ─► actions
                                   │                         ▲                          │
                                   └─────────────────────────┘                          ▼
                                                                           presence (evento)
models / events são folhas (não importam ninguém)
runtime é o único ponto de fiação
```
Aprendizagem e presença entram como dependências injetadas no runtime; `actions` não
conhece `patterns` (recebe providers), e `intelligence` não importa `actions`.

- Comunicação entre módulos: `models.py` (dados) + `events.py` (notificações).
- Sem ciclos: `intelligence` não importa `actions`; quando uma sugestão precisa de ação,
  `runtime` injeta a fábrica (`ProactiveEngine.action_for`).
- Eventos têm guarda de ciclo: uma mesma cadeia não republica o mesmo nome; profundidade
  máxima 12. Cadeias legítimas (janela → contexto → decisão → sugestão → ação) passam.

## Decisões e justificativas

| Decisão | Motivo |
|---|---|
| Python stdlib apenas | máquina de 8 GB; zero instalação; inicialização em ~0,1 s |
| Busca de janela por `hyprctl` a cada evento | o socket2 entrega eventos, mas a consulta é a fonte de verdade (evita parsing frágil de payload) |
| Watchdog de polling (2 s) além do socket | resiliente a reconexão/perda de eventos do compositor |
| Interpretador determinístico, não LLM | custo/latência previsíveis; permite explicar cada inferência com evidências |
| LLM opcional e restrito a chat | decisões automáticas nunca dependem de rede/hallucination |
| Confiança obrigatória em todo contexto | evita apresentar inferência como fato (requisito de produto) |
| Memória como agregados (dia/app/categoria) + fatos curtos | retenção baixa, sem conteúdo privado, ainda pesquisável |
| Títulos nunca persistidos | privacidade: são usados na inferência em memória volátil |
| HTTP em loopback + checagem de `Origin` | UI sem Electron; bloqueia POSTs vindos de sites abertos no navegador |
| Ações em `argv` fixo, sem shell | impede execução arbitrária vinda do modelo |
| Risco define confirmação (`confirm_risk`) | `append_note` (arquivo) sempre confirma; `notify` pode rodar direto se a política permitir |

## Eventos canônicos

`active_window_changed`, `window_title_changed`, `application_opened`,
`application_closed`, `workspace_changed` (reservado), `context_changed`, `idle_changed`,
`observation_recorded`, `memory_created|updated|deleted`, `decision_made`,
`question_asked|answered|dismissed`, `preference_learned`,
`suggestion_created|dismissed`, `action_requested|approved|rejected|completed|failed`,
`monitoring_state_changed`, `system_error`.

## Memória

Tabela única `memories`, com `kind` separando:

- `observation` — fatos agregados (uso por app/dia, última sessão).
- `inference` — interpretação com `confidence` e TTL curto (24 h).
- `context` — atividade agregada por dia/categoria (30 dias).
- `preference` / `project` — criadas pelo usuário ou por integrações futuras.

Regras: fingerprint estável (dedupe), `merge_aggregate` para séries, TTL por linha,
busca por `LIKE` (SQLite, sem FTS para manter o arquivo pequeno), *trim* por
`max_observations`.

## Proatividade

Antes de qualquer sugestão: debounce (usuário se acomodando), modo silencioso,
proatividade global, quiet hours, orçamento/hora, máximo pendente, cooldown global,
dedupe por chave (≥ 30 min) e confiança mínima do contexto. Toda supressão é contada em
`proactive.suppressed` para auditoria.

## Segurança

- Nenhum comando shell é construído por string; `subprocess.run(argv)` com timeout.
- `open_url` aceita apenas `http`/`https`.
- `append_note` escreve somente no caminho configurado (`~/Ambient/notes.md` por padrão).
- `allow_commands = false` e não existe ferramenta de execução de comandos.
- Modelo nunca escolhe ferramenta: apenas o usuário/runtime criam `ActionRequest`.

## Privacidade

Coletado: classe do app, título (volátil), workspace, PID, duração de foco.
Persistido: app, categoria, duração, confiança, evidências curtas (`app:code`), inferência.
Não coletado: teclado, tela, conteúdo de arquivos, histórico de navegação, clipboard.
Desligar: `POST /api/monitoring {"enabled":false}` ou botão `Pausar monitoramento`.
Apagar: por memória (`DELETE /api/memories/{id}`), por tipo (`?kind=observation`),
todas (`DELETE /api/memories`), além de TTL automático.

## Camada semântica (v0.3)

```
WindowState + ActivityContext + compartilhamentos explícitos
        │
        ▼
SourceRegistry  ── window | project | document | browser | explicit ──► [Fact]
        │                                        (cada uma ligável/desligável)
        ▼
SemanticInterpreter ── combina por peso, separa fato de inferência, RECUSA sem evidência
        │
        ├──► SemanticContext {activity, intent, project, technologies, entities,
        │                      evidence, facts, inferences, confidence,
        │                      source_types, branch, reference, project_gap_days}
        │
        ├──► ContextGraph (graph_nodes / graph_edges, SQLite)
        └──► MemoryEngine (kind=project, TTL 120 d, sem títulos)
```

### Contrato das fontes

```python
class ContextSource:
    name: str
    def available() -> (bool, str)      # por que está indisponível
    def collect(SourceInput) -> list[Fact]
```

`Fact(kind, value, source, evidence, confidence, fact: bool, meta)`:
`fact=True` é observação (app, nome de arquivo, branch); `fact=False` é inferência
(categoria, intenção). O interpretador só descreve quando há ≥ 2 fatos fortes, ou um
projeto + 1 fato forte, ou ≥ 2 fontes concordando, ou compartilhamento explícito; caso
contrário devolve `None`. Confiança:

```
0,28 + 0,32·conf_atividade + 0,10·min(fontes,3)/3 + 0,12·min(fatos,6)/6 (+0,10 projeto, +0,06 explícito)
```

limitada a `[0,10; 0,95]` e ao mínimo `semantic.min_confidence` (0,45).

### Limites de privacidade, por fonte

| Fonte | Lê | Persiste |
|---|---|---|
| window | app, título (memória volátil), categoria | app/categoria (memória existente) |
| project | manifestos, `.git/HEAD`, README (título), TODO.md de `project_roots` | nome, tecnologias, branch no grafo |
| document | nome/extensão do título | nada além do nome no contexto |
| browser | tópico do título | nada (domínio só se compartilhado) |
| explicit | o que o usuário envia (arquivo até `max_file_bytes`) | resumo com TTL de 14 dias |

### Grafo de contexto

Nós `kind:name` (`project`, `app`, `technology`, `activity`, `memory`, `intent`), arestas
`(src, dst, relation)` com peso incremental. Relações atuais: `usa`, `envolve`,
`aberto_em`, `presente_em`. Tudo em SQLite comum — sem banco vetorial, sem embeddings.

### Sugestões semânticas

- `_semantic_project_return` — projeto reaberto após ≥ 2 dias (`project_gap_days`),
  confiança 0,7; sugere retomar o contexto anterior.
- `_semantic_reference` — referência técnica aberta ao lado de código com projeto
  conhecido, confiança 0,66; ação `append_note` (risco médio, sempre confirmada).

Ambas passam pelos mesmos gates, dedupe e feedback da v0.2 (`suppressed` mostra `idle`,
`feedback`, `cooldown`, `dedupe`, `budget`, `gate`).

## Detecção de inatividade (v0.3)

```
logind IdleHint ──(autoritativa)──┐
                                  ├──► IdleMonitor ──idle_changed──► Runtime
hyprctl cursorpos + janela ───────┘        (transições apenas)
```

- `source = auto|logind|heuristic|off`. Em `auto`, o logind é verificado a cada ciclo; se
  não responde, degrada para a sonda de compositor (registrando `probe_error`).
- `check_interval` (15 s) e `idle_after_seconds` (300 s) configuráveis; limite em `[30 s, 2 h]`.
- Toda troca de janela chama `report_activity`, que zera o cronômetro.
- Em `idle_changed: idle=True`: `Runtime` fecha uso/contexto, `PatternEngine.set_paused`,
  `ProactiveEngine.set_paused`. Em `idle=False`: cronômetros reiniciam (`resume_behavior`).
- `ext-idle-notify-v1` **não** é usado por exigir cliente Wayland (dependência nativa);
  `logind` cobre o mesmo sinal quando `hypridle`/`swayidle` está ativo.

## Integração com o sistema (v0.3)

```
UI / CLI ──► ServiceManager ──► systemctl --user ──► ambient.service
                  │                                        │
                  ├─ unit render + daemon-reload           ├─ ExecStart absoluto
                  ├─ verificação via is-enabled/show       ├─ Restart=on-failure
                  └─ journalctl --user -u ambient          └─ graphical-session.target
```

- Unidade escrita em `$XDG_CONFIG_HOME/systemd/user/ambient.service` (nunca em
  `/etc/systemd`); nenhuma operação privilegiada.
- `enable`/`disable` são confirmados consultando o systemd; um arquivo escrito não é prova.
- `disable` nunca apaga unidade, banco, memórias ou configuração; `--stop` é uma escolha.
- Instância única por `flock` no pid file: o segundo daemon encerra com mensagem clara.
- Ambiente gráfico: o UWSM importa `HYPRLAND_INSTANCE_SIGNATURE`/`WAYLAND_DISPLAY` para o
  `systemd --user`; `doctor` e `service status` informam quando isso falta.
- Diagnóstico (`doctor`) verifica Python, Hyprland, socket2, banco, estado, binários
  opcionais, logind, porta, systemd, unidade, autostart, serviço e ambiente.

## Inteligência interativa (v0.4)

```
context + semantic ──► AskEngine ──gates──► Question (SQLite) ──UI/API──► resposta
                          │                                    │
                          │                          PreferenceLearner
                          │                                    │ só confirmed
                          ▼                                    ▼
                 suppressed[*] (auditoria)      SemanticEngine (fato=inferência)
                                                SuggestionScorer (prioridade)
```

### Perguntas (ASK)

Perguntar é uma decisão de terceira via: nem agir com confiança insuficiente, nem fingir que
sabe. A pergunta só nasce na faixa `[min_confidence, max_confidence]` (0,42–0,68), com
contexto assentado (`min_settle_seconds`), e passa por: ASK ligado, sem pergunta pendente
acima do limite, orçamento/hora, cooldown, horário silencioso, resposta confirmada inexistente,
pergunta não repetida em `repeat_after_seconds` e menos de `dismiss_limit` dispensas da mesma
pergunta. Toda recusa incrementa `suppressed` (`disabled`, `pending`, `budget`, `cooldown`,
`quiet`, `known`, `repeat`, `dismissed`). Perguntas têm TTL próprio e nunca bloqueiam a
observação: quem não responde simplesmente perde a pergunta.

Construtores atuais: ambiguidade estudo/desenvolvimento (evidências divididas), confirmação
de atividade na faixa, projeto atual, associação de referência e continuação após ausência.

### Preferências

`interaction_answers` guarda cada resposta com dia e contexto; `learned_preferences` guarda
um agregado por chave (`activity_domain`, `project_current:<nome>`, `reference_association`,
`continuation:<categoria>`). Regras:

| Evidência | Status | TTL | Uso |
|---|---|---|---|
| 1 resposta | `inferred` | 14 dias | não suprime pergunta nem vira fato |
| 2 consistentes em ≥ 2 dias, ou 3 consistentes | `confirmed` | nenhum | suprime nova pergunta, vira fato `preference` |
| respostas divergentes | `contested` | 14 dias | confiança baixa; sistema não escolhe lado |

Só `confirmed` alimenta `SemanticEngine` (Fact `fact=False`, `source=preference`) e o escore de
sugestões. Edição marca `confirmed` (correção explícita do usuário); exclusão remove linha e
não mexe em nenhuma outra tabela.

### Priorização de sugestões

`SuggestionScorer` soma à confiança contextual um ajuste baseado em taxa de aceitação
suavizada (Laplace) da chave exata e da família (prefixo antes de `:`), pressão de rejeições
repetidas, familiaridade e preferências confirmadas. O resultado entra em
`suggestion.payload.priority` e sugestões abaixo do piso são suprimidas em
`proactive.suppressed.priority`. O escore é **consultivo**: nenhum gate da v0.2 é relaxado e
nenhuma sugestão é criada por ele.

## Confiabilidade (v0.4)

| Problema encontrado | Correção |
|---|---|
| Toggles da UI viviam só na memória (perdidos em restart/crash) | `RuntimeSettings` grava JSON atômico em `~/.local/state/ambient/settings.json` e sobrepõe ao TOML na inicialização; estado do onboarding também é persistido |
| `status()` chamava `show` + `is-enabled` a cada 4 s | uma única chamada `show` (inclui `UnitFileState`) e cache de 20 s; `environment_hint` cacheado por 60 s |
| Timer de debounce podia disparar depois de fechar o SQLite | `ProactiveEngine.shutdown()` no início de `Runtime.stop()`, antes de fechar stores |
| Thread de tick podia tocar o banco após `stop()` | `_running=False` + join (3 s) antes do fechamento |
| `IdleMonitor.stop()` não aguardava a thread | join limitado a `check_interval` |
| `SemanticEngine.update/share` concorrentes (evento + API) | `RLock` em update/share/shared_items |
| `api.py` PATCH sem guarda de `int()`/payload | bloco com 400 e rotas de preferência validadas |
| Expressão `"api" in título` casava “capital” | `reference_signal()` com limites de palavra; `.md`/config deixaram de ser código-fonte |
| `MemoryEngine` manipulava `_conn`/`_lock` | `MemoryStore.trim_oldest(n)` |

## Riscos técnicos e mitigações

| Risco | Mitigação |
|---|---|
| Eventos do Hyprland perdidos / socket reconectando | cliente reconecta a cada 2 s e o watchdog reconsulta |
| Inflação de memória | TTL + limite de linhas + agregados |
| Spam de sugestões | quatro gates independentes + dedupe + orçamento |
| Provedor remoto indisponível | `ProviderError` capturado, resposta degradada explícita |
| Prompt injection via título de janela | títulos entram apenas como texto em regras determinísticas, nunca no prompt do provedor |
| Padrão espúrio virar sugestão | múltiplos dias/ocorrências + consistência + limiar de previsão + feedback negativo |
| Restaurar contexto errado | só foca janelas já abertas, com confirmação; apps ausentes são listados |
| Capacidade externa maliciosa | checagem de permissões antes do import; risco e schema declarados; sem shell |
| Notificação virar spam | presença opt-in, 1 por 2 min, substitui a anterior, e só reage a sugestões já filtradas |
| Crescimento do banco por amostras | poda por retenção (21 dias) e teto de 4.000 linhas |
