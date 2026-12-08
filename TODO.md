# TODO — Ambient

Estado: **v0.4 funcional**. Núcleo Hyprland, aprendizagem (padrões/previsão/feedback/workspaces),
capabilities, presença, **consciência semântica**, **detecção de inatividade**,
**integração completa com systemd --user** (interface + CLI) e
**inteligência interativa** (ASK, preferências, priorização de sugestões, toggles persistentes).
Suíte: **199 testes** (`python3 -m unittest discover -s tests -t .`).

Leia `docs/ARCHITECTURE.md` antes de mudar a fiação (`ambient/runtime.py`).

## Como retomar

```bash
python3 -m unittest discover -s tests -t .     # deve ficar 100% verde
python3 main.py doctor                         # diagnóstico real do ambiente/serviço
python3 main.py once --seconds 10              # Hyprland real
python3 main.py once --demo --seconds 28       # pipeline completo sem Hyprland
python3 main.py run                            # daemon + UI em 127.0.0.1:8765
python3 main.py service status                 # systemd --user
python3 main.py semantic                       # contexto semântico + fontes + grafo
python3 main.py idle                           # detecção de ausência
python3 main.py interaction                    # perguntas pendentes + preferências
```

Ponto único de composição: `AmbientRuntime.__init__`. Módulos de núcleo não se importam
entre si; comunicam por `models.py` + `events.py`. Exceção deliberada: `runtime` injeta
providers de `patterns`/`semantic` em `intelligence`, `proactive` e `actions`.

## Concluído na v0.3 (não refazer)

- [x] **Idle detection** — `ambient/system/idle.py`. Fontes: `logind` (`IdleHint`,
  autoritativa) e fallback de compositor (`hyprctl cursorpos` + janela/título), sem ler
  teclado. Transições publicam `idle_changed` uma única vez; `IdleMonitor.snapshot()`
  expõe fonte ativa, limite, última atividade e contagens. Config em `[idle]`, UI e CLI.
- [x] **Pausa real de foco** — `Runtime._on_idle_changed` fecha a fatia de uso/contexto,
  `PatternEngine.set_paused` impede amostragem, `ProactiveEngine.set_paused` impede
  sugestões (`suppressed["idle"]`). Ao retomar, os cronômetros reiniciam.
- [x] **Semantic Context Engine** — `ambient/semantic/`. Fontes independentes
  (`window`, `project`, `document`, `browser`, `explicit`), interpretador determinístico
  com fatos vs. inferências, `confidence` e recusa explícita sem evidência.
- [x] **Project awareness** — `ProjectIndex` varre **apenas** `semantic.project_roots`
  (profundidade 2, cache 120 s) e lê metadados: manifestos, branch git (`.git/HEAD`),
  título do README e presença de TODO.md. Nunca lê conteúdo de código.
- [x] **Document/Browser awareness** — tipo de documento pela extensão no título;
  navegador contribui tópico e “referência técnica”, **sem** derivar/persistir domínio.
- [x] **Explicit Context Sharing** — `POST /api/semantic/share` (`text|project|url|file`),
  formulário na UI, TTL de 30 min em memória, registro em memória com TTL de 14 dias.
- [x] **Context Graph** — `ambient/semantic/graph.py`: `graph_nodes`/`graph_edges` no
  mesmo SQLite, pesos, `summary`/`neighbors`/`explain`, painel na UI.
- [x] **Semantic Memory** — projeto+tecnologias+atividade em memória (`kind=project`,
  120 dias), dedupe por fingerprint, sem títulos.
- [x] **Semantic Suggestions** — regras `_semantic_project_return` (retorno após ≥ 2 dias)
  e `_semantic_reference` (docs ao lado do código, com ação `append_note` confirmada).
- [x] **System Manager** — `ambient/system/service_manager.py`: unidade gerada, `enable`
  verificado por `systemctl is-enabled`, `disable` sem apagar nada, status por
  `systemctl show`, logs por `journalctl --user`, erros legíveis, `MemoryHigh`.
- [x] **Primeira execução** — `ambient/system/onboarding.py` grava config de usuário só
  se ela não existir; autostart opcional e desligado por padrão; UI acessível por teclado.
- [x] **CLI** — `doctor`, `service status|start|stop|restart|enable|disable|logs`,
  `idle`, `semantic`.
- [x] **Instância única** — `flock` em `~/.local/state/ambient/ambient.pid`.

## Concluído na v0.4 (não refazer)

- [x] **Reliability** — revisão de concorrência e ciclo de vida: `ProactiveEngine.shutdown()`
  cancela o debounce antes de fechar os bancos; o tick é encerrado antes do SQLite;
  `IdleMonitor.stop` faz join; `SemanticEngine` tem lock (update/share concorrentes);
  PATCH/POST inválidos têm tratamento; `MemoryStore.trim_oldest` elimina o acesso a
  `_conn`/`_lock` privados.
- [x] **Toggles persistentes** — `ambient/system/settings.py` grava JSON atômico em
  `~/.local/state/ambient/settings.json`; monitoramento, silêncio, proatividade, presença,
  idle, fontes semânticas, ASK e frequência sobrevivem a restart/crash. Verificado com
  restart real do systemd.
- [x] **Systemd sem polling desnecessário** — `status()` faz **uma** chamada
  (`show` inclui `UnitFileState`) e cacheia por 20 s; `environment_hint` cacheia por 60 s.
  Antes eram até 3 subprocessos a cada poucos segundos.
- [x] **Expressões de intenção** — `reference_signal()` usa limites de palavra (antes
  “capital” virava referência de API); `.md`/config deixaram de valer como código-fonte;
  “make/uv/code” ambíguos saíram da regra de dev-tool.
- [x] **Interactive ASK** — `ambient/interaction/ask.py`: faixa 0,42–0,68, perguntas de
  atividade/projeto/referência/continuação, cooldown, orçamento/hora, limite de pendentes,
  expiração, repetição, dispensa dupla, “já sei a resposta”, horário silencioso. Nunca bloqueia.
- [x] **Preference Learning** — `ambient/interaction/preferences.py` + store: 1 resposta =
  `inferred` com TTL; 2 consistentes em dias distintos (ou 3) = `confirmed`; divergência =
  `contested`; edição e exclusão na UI; preferências confirmadas viram evidência semântica.
- [x] **Suggestion Intelligence** — `ambient/intelligence/scoring.py`: confiança + aceitação
  exata/família + rejeições + familiaridade + preferências; piso de prioridade e
  `suppressed.priority`.
- [x] **UI de interação** — perguntas pendentes, respostas recentes, preferências, histórico
  de feedback, frequência e desligar ASK, mantendo a identidade visual.
- [x] **Testes** — 32 novos (faixa intermediária, duplicata, dispensa, expiração, persistência,
  contradição, recuperação após restart, persistência de settings, cache do systemd).

## Prioridade 1 — próximo passo

- [ ] **Ação na pergunta**: notificação `notify-send --action` com “Sim/Não” para responder
  sem abrir a UI (mesma política de confirmação).
- [ ] **Calibração do aprendizado**: medir com uso real quantas perguntas são respondidas vs.
  ignoradas e ajustar `min_confidence`/cooldown; expor taxa de resposta no `doctor`.

## Prioridade 2 — inteligência

- [ ] Casar entidades do grafo com memória `project` para prever arquivo/issue (exige
  armazenar metadados de projeto explicitamente — nunca títulos crus).
- [ ] Aprendizado de workspace: sugerir salvar um workspace após N ocorrências do mesmo
  conjunto de apps.
- [ ] Interpretador semântico com LLM **opcional** (`semantic.allow_llm`), apenas sobre
  fatos já coletados, com o mesmo caminho de recusa e nunca para executar ações.

## Prioridade 3 — operação e integrações

- [ ] Segundo backend de compositor (KDE/GNOME) mantendo contrato `Snapshot`.
- [ ] Notificações com botões (`notify-send --action`) para aprovar sem abrir a UI.
- [ ] Waybar module consumindo `/api/state` (inclui `idle` e `system`).
- [ ] Ações adicionais: `set_workspace` via `hyprctl dispatch`, `pause_media` (playerctl).
- [ ] Empacotamento AUR/PKGBUILD; instalação da unidade no `install`.

## Dívida técnica conhecida

- `ActivityContext.key()` inclui a lista de apps recentes; com muitas janelas o contexto
  pode oscilar (afeta quantas amostras e eventos são gerados).
- `ProjectIndex` só descobre projetos em `project_roots`; não há “adicionar projeto atual”
  por caminho arbitrário fora delas (por design), mas falta um jeito de autorizar um
  diretório pela UI (hoje: editar config e reiniciar).
- `SemanticEngine` atualiza em cada troca de janela; com repositórios enormes o scan é
  cacheado (120 s) mas ainda é I/O em thread de evento — considerar mover para o tick.
- `ServiceManager.status()` ainda invoca systemctl a cada 20 s por instância; um segundo
  cache compartilhado entre processos exigiria IPC (não vale a complexidade hoje).
- Testes de API emitem `ResourceWarning` ao não fechar respostas de erro HTTP (cosmético).
- `learned_preferences` não tem retenção própria: linhas `inferred` expiram na leitura, mas
  continuam no banco até edição/exclusão (volume é baixo: poucas perguntas por dia).
- `ScriptedSource` (demo) grava em `~/.local/share/ambient/ambient-demo.db`.

## Não fazer

- Não adicionar captura de teclado, screenshots contínuos ou leitura de conteúdo de janelas.
- Não persistir títulos de janela nem histórico de navegação.
- Não permitir que o modelo escolha ou execute comandos de shell.
- Não ligar provedor remoto por padrão nem enviar títulos/arquivos a ele.
- Não habilitar autostart sem ação explícita do usuário.
- Não introduzir Electron, dependências pesadas ou banco externo.
- Não transformar padrão frágil em sugestão (violaria a regra de não incomodar).
