# Exemplo de capacidade externa

Cópias destes dois arquivos habilitam uma ferramenta extra no Ambient sem tocar no
código do núcleo.

```bash
mkdir -p ~/.config/ambient/capabilities
cp examples/capabilities/clock.toml ~/.config/ambient/capabilities/
cp examples/capabilities/clock_capability.py ~/.config/ambient/capabilities/
# o módulo precisa ser importável:
PYTHONPATH=~/.config/ambient/capabilities python3 main.py run
```

Depois abra a interface → **Capacidades** → *recarregar*. A ferramenta `clock_now`
aparece em `python3 main.py tools` e em `GET /api/tools`.

Regras aplicadas pelo loader:

- `permissions` do manifesto precisam estar em `[actions] granted_permissions`;
- o handler só é importado **depois** da checagem de permissões;
- nome de ferramenta duplicado é recusado;
- risco `medium`/`high` exige confirmação explícita, como qualquer ferramenta interna.
