# Estrutura do Projeto — TOTVS Food Importação de Produtos

## Árvore de Arquivos

```text
ImportacaoPlanilhaTOTVS/
├── api.py                          # API FastAPI — endpoints HTTP
├── requirements.txt                # Dependências Python
├── Dockerfile                      # Imagem de produção (Python 3.12 + uvicorn)
├── docker-compose.yml              # Para rodar sozinho (a VPS usa o compose do msti-vps)
├── Procfile                        # Legado do deploy antigo no Render (sem uso)
├── PlanilhaImportaçãoLojaComValidação.xlsm  # Template oficial TOTVS Food 5.0
├── templates/
│   └── index.html                  # Interface web (upload + download + aviso fiscal)
├── static/                         # Arquivos estáticos (CSS, JS)
├── data/                           # Volume (montado em /app/data); kb.db fora do git e da imagem
│   ├── fiscal.db                   # Base fiscal oficial (NCM, CEST, TOTVS)
│   └── kb.db                       # Base de Conhecimento (SQLite)
└── src/
    ├── config.py                   # Mapeamentos, regras e defaults
    ├── reader.py                   # Leitura de planilhas do cliente
    ├── transformer.py              # Transformação e normalização dos dados
    ├── validator.py                # Validação de campos obrigatórios e formatos
    ├── writer.py                   # Geração do Excel de saída e relatório de erros
    ├── kb_repository.py            # Base de Conhecimento: SQLite em data/kb.db ou Postgres via DATABASE_URL
    ├── kb_migrar.py                # Copia a Base de Conhecimento entre bancos (usado na saída do Supabase)
    └── main.py                     # CLI (linha de comando)
```

---

## Fluxo de Processamento

```text
Planilha cliente (.xls/.xlsx/.xlsm/.csv)
        │
        ▼
   reader.py          → lê e normaliza cabeçalhos (sem acento, maiúsculo)
        │
        ▼
   transformer.py     → renomeia colunas via COLUMN_MAP, descarta não mapeadas,
                         aplica formatadores, preenche defaults fiscais fixos,
                         gera códigos sequenciais, copia Nome Produto → textos
        │
        ▼
   validator.py       → valida obrigatórios, formatos (dígitos, decimal),
                         detecta duplicatas de código
        │
        ├── linhas válidas ──▶ writer.py → PlanilhaImportaçãoLoja.xlsm
        └── linhas com erro ─▶ writer.py → erros.xlsx
```

---

## src/config.py

Central de configuração. Não contém lógica — só dados.

### `COLUMN_MAP`

Mapeamento `coluna do cliente (normalizada)` → `coluna do template TOTVS`.
Apenas as colunas listadas aqui são lidas da planilha do cliente. Todas as demais são descartadas.

| Chave (cliente) | Valor (template) |
| --- | --- |
| CODIGO PRODUTO VENDA | Código Produto |
| NOME PRODUTO | Nome Produto |
| PRODUTO PESAVEL? | Pesável |
| VENDA FRACIONADA? | Permitir Venda Fracionada |
| UNIDADE DE MEDIDA | Unidade |
| GRUPO | Grupo |
| SUBGRUPO | SubGrupo |
| PRECO DE COMPRA | Preço Compra |
| PRECO DE VENDA | Preço Venda |
| LOCAL DE IMPRESSAO (COZINHA, BAR, ETC) | Local Impressão |
| CODIGO BENEFICIO FISCAL | CodigoBeneficioRBC |
| REDUCAO ICMS (%) | PER_REDUCAO_BC_ICMS |

### `FIELD_FILL_DEFAULTS`

Valores aplicados quando o campo vier vazio na planilha do cliente.

| Campo | Default |
| --- | --- |
| Unidade | UN |
| Preço Venda | 0,00 |
| Preço Compra | 0,00 |

### `REQUIRED_FIELDS`

Campos obrigatórios: `Código Produto`, `Nome Produto`, `Unidade`, `Preço Venda`.

### `FIELD_RULES`

Regras de validação por coluna:

- `digits` — somente dígitos, comprimento fixo (NCM=8, CEST=7, CFOP=4)
- `currency` — valor monetário (Imposto, PER_REDUCAO_BC_ICMS)
- `decimal` — número decimal com vírgula (Quantidade Estoque, Quantidade Mínima)

### `TEMPLATE_DEFAULTS`

Defaults para colunas do template. Campos fiscais fixos (Simples Nacional):

| Campo | Valor |
| --- | --- |
| COD_NCM | 21069090 |
| CFOP_Venda | 5102 |
| Tributo | I |
| Imposto | 0 |
| CSOSN | 1 |
| CST_CSOSN_Venda | 102 |
| PIS | *(vazio)* |
| COFINS | *(vazio)* |
| CSOSN_Entrada | *(vazio)* |
| Cod_CEST | *(vazio)* |

### `TEMPLATE_COLUMNS`

Lista ordenada com as 98 colunas do template TOTVS Food 5.0 (aba `Produtos`).
Define a ordem exata de saída, espelhando a versão atual de `PlanilhaImportaçãoLojaComValidação.xlsm`,
incluindo os campos de IBS/CBS.

---

## src/reader.py

```python
read_client_file(path: Path) -> pd.DataFrame
```

- Aceita `.xls` — lê aba `1. Produtos de Venda` com `header=1` (pula linha 0 de títulos de seção)
- Aceita `.xlsx`, `.xlsm` — auto-detecção de cabeçalho:
  - Tenta `header=0`; se nenhuma coluna bater com `COLUMN_MAP`, recarrega com `header=1` (aba `1. Produtos de Venda`)
  - Suporta tanto planilhas simples (1 linha de cabeçalho) quanto o template TOTVS Food 5.0 (2 linhas: títulos de seção + nomes de campo)
- Aceita `.csv` (detecção automática de encoding e separador)
- Normaliza nomes de colunas: remove acentos, uppercase, colapsa espaços e quebras de linha
- Retorna DataFrame com todas as colunas como `str`, sem linhas totalmente vazias

---

## src/transformer.py

```python
transform(df, column_map, template_defaults, template_columns, field_fill_defaults) -> pd.DataFrame
```

**Etapas internas:**

1. Renomeia colunas via `COLUMN_MAP`
2. **Descarta** todas as colunas que não vieram via `COLUMN_MAP` (evita passthrough de dados do cliente)
3. Limpa texto (strip, colapso de espaços)
4. Converte automaticamente colunas SIM/NÃO → 1/0
5. Normaliza `Unidade` → sigla TOTVS (ex: `unitario` → `UN`, `quilo` → `KG`, `litro` → `LT`)
6. Sanitiza `Nome Produto`: remove acentos e caracteres inválidos para SQL (`'`, `"`, `;`, `&`, `%`, etc.) — mantém letras, números, espaços e pontuação básica
7. Gera `Código Produto` sequencial para linhas sem código (ordenado por SubGrupo, pula códigos existentes)
8. Aplica `FIELD_FILL_DEFAULTS` (Preço Venda e Preço Compra → `0,00` se vazios)
9. Aplica formatadores:
   - `_to_number` → `4,00` (Preço Venda, Preço Compra — número decimal sem R$)
   - `_to_bool` → SIM/S/X → 1, NÃO/N → 0
10. Copia `Nome Produto` → `Texto Fiscal`, `Texto Botão Touch`, `Texto Botao Pocket` (quando vazios)
11. Preenche todas as colunas do template com `TEMPLATE_DEFAULTS` (inclui valores fiscais fixos)
12. Retorna DataFrame na ordem exata de `TEMPLATE_COLUMNS`

**Mapeamento `_UNIT_MAP` (principais):**

| Cliente | TOTVS |
| --- | --- |
| unitario, unidade, und | `UN` |
| kg, quilo, quilograma | `KG` |
| grama, gr, g | `GR` |
| litro, lt, l | `LT` |
| ml, mililitro | `ML` |
| caixa, cx | `CX` |
| pacote, pct | `PCT` |

Valores já em sigla passam sem alteração. Valores desconhecidos são mantidos como vieram.

---

## src/validator.py

```python
validate(df, required_fields, field_rules) -> list[ValidationError]
```

**`ValidationError`** (dataclass): `row`, `field`, `value`, `reason`

**Validações:**

- Campos obrigatórios vazios
- Duplicatas de `Código Produto`
- Formato decimal com vírgula (Quantidade Estoque, Quantidade Mínima)

Linhas com erros são **excluídas** do arquivo de saída e listadas em `erros.xlsx`.

---

## src/writer.py

```python
write_output(df, output_path, template_path, numero_loja)  # Gera PlanilhaImportaçãoLoja.xlsm
write_error_report(errors, path)                           # Gera erros.xlsx
```

**Arquivo de saída:**

- Copia o template `.xlsm` (preserva macros e validações)
- Escreve os dados na aba `Produtos` a partir da linha 3
- 98 colunas na ordem exata do template

**Relatório de erros:**

- Cabeçalho vermelho, linhas amarelas
- Colunas: Linha, Campo, Valor Informado, Motivo do Erro

---

## api.py — Endpoints HTTP

| Método | Rota | Descrição |
| --- | --- | --- |
| GET | `/` | Interface web (index.html) |
| POST | `/processar` | Recebe planilha, processa, retorna JSON com stats, erros e arquivos em base64 |
| GET | `/api/cnpj?cnpj=` | Consulta CNPJ / IE (CNPJ.ws, reserva CNPJá sem IE; cache de 48h) |

**Resposta de `/processar`:**

```json
{
  "stats": { "total": 100, "exportados": 98, "rejeitados": 2 },
  "erros": [{ "linha": 5, "campo": "Nome Produto", "valor": "", "motivo": "Campo obrigatório vazio" }],
  "arquivo": "<base64 do xlsm>",
  "arquivo_erros": "<base64 do erros.xlsx ou null>"
}
```

Após conversão bem-sucedida, a interface exibe:
> **LEMBRE-SE** de ajustar os dados fiscais na manutenção em massa, arquivo gerado com regra do simples nacional com NCM 21069090!

---

## src/main.py — CLI

```bash
python src/main.py planilha_cliente.xlsx
python src/main.py planilha_cliente.xlsx -o saida.xlsm -e erros.xlsx
```

Executa o mesmo pipeline da API em modo terminal. Retorna exit code `0` (sem erros) ou `1` (com erros).

---

## Arquivo de Saída — PlanilhaImportaçãoLoja.xlsm

Formato compatível com importação direta no TOTVS Food 5.0.
Aba: `Produtos` | 98 colunas na ordem exata do template oficial macro-enabled.

| Coluna | Formato | Observação |
| --- | --- | --- |
| Código Produto | inteiro (string) | Auto-gerado se vazio |
| Nome Produto | texto | Fonte para Texto Fiscal/Touch/Pocket |
| Preço Venda | `4,00` | Default `0,00` |
| Preço Compra | `4,00` | Default `0,00` |
| COD_NCM | `21069090` | Fixo — Simples Nacional |
| CFOP_Venda | `5102` | Fixo |
| CSOSN | `1` | Fixo |
| CST_CSOSN_Venda | `102` | Fixo |
| Pesável | `0` ou `1` | SIM/NÃO convertido |
| Texto Fiscal | texto | Cópia de Nome Produto |
| CST_IBS_CBS | — | Campo tributário IBS/CBS |
| ClassTribIBSCBS | — | Classificação tributária IBS/CBS |
| PercentualCBS | — | Campo tributário IBS/CBS |
| PercentualIBSUF | — | Campo tributário IBS/CBS |
| PercentualIBSMun | — | Campo tributário IBS/CBS |

---

## Deploy

Desde 09/12/2026 a produção roda na VPS da MSTI, em `tecnico.mstiautomacao.com.br/ferramentas/`, junto com o painel e o site. Quem sobe os serviços é o repositório privado `msti-vps`, com um `docker compose` único atrás do Caddy. O login é o do painel.

- **Pasta na VPS:** `~/msti/ImportacaoPlanilhaTOTVS` (ao lado de `msti-vps`, `painel-msti` e `site-msti`)
- **Container:** `msti-ferramentas-1`, porta `8000` só na rede interna do compose
- **Runtime:** Python 3.12 / uvicorn (`Dockerfile`)
- **Configuração:** `~/msti/env/ferramentas.env` (permissão 600, fora do git), só com `KB_ADMIN_PASSWORD`; `./data` montado em `/app/data`
- **Limite de memória:** 600 MB
- **Caminho `/ferramentas/`:** URLs internas sem `/` no início (`'api/...'`, `'static/...'`). Com `/`, a chamada cai no painel.

O `docker-compose.yml` deste repositório serve para rodar o projeto sozinho; a VPS usa o compose do `msti-vps`. O `Procfile` é do deploy antigo no Render e não é usado.

### Atualizar produção

1. Faça o commit e o push no `main`.
2. Na VPS:

```bash
cd ~/msti/msti-vps && ./deploy.sh
```

O `deploy.sh` faz `git pull` nos 4 repositórios e reconstrói só o que mudou. Para conferir:

```bash
docker logs --tail 20 msti-ferramentas-1
```

### Base de Conhecimento (banco)

Desde 07/12/2026 a Base de Conhecimento fica em SQLite, no arquivo `data/kb.db` do volume. Antes ficava no Supabase (projeto BDIMPORTFOOD), que no plano gratuito pausava o projeto após 7 dias sem uso.

- **Sem `DATABASE_URL` no `.env`:** o site usa `data/kb.db`. Com `DATABASE_URL` definido, volta a usar o Postgres indicado.
- **Backup na VPS da MSTI:** o `backup.sh` do `msti-vps` inclui a `kb.db`, mas ainda não está ativo (falta autorizar o rclone no Drive da MSTI).
- **Backup provisório:** até lá, a VPS antiga continua enviando toda semana (domingo, 3h30) a cópia da base de 09/12, quando o serviço foi migrado, para `gdrive-crypt:totvs-kb`, mantendo 8 cópias. **Artigos criados ou editados depois de 09/12 não estão nesse backup.** O serviço da VPS antiga foi apagado em 10/12; lá só ficaram a cópia da base e o script.

Restaurar um backup na VPS da MSTI:

```bash
rclone copy gdrive-crypt:totvs-kb/totvs-kb-AAAA-MM-DD.db.gz /tmp/
gunzip /tmp/totvs-kb-AAAA-MM-DD.db.gz
cd ~/msti/msti-vps
docker compose stop ferramentas
cp ../ImportacaoPlanilhaTOTVS/data/kb.db ../ImportacaoPlanilhaTOTVS/data/kb.db.antes-restauracao
sudo cp /tmp/totvs-kb-AAAA-MM-DD.db ../ImportacaoPlanilhaTOTVS/data/kb.db
docker compose start ferramentas
```

Copiar a base para outro banco (o destino precisa estar vazio; linhas e conteúdo são conferidos ao final):

```bash
cd ~/msti/msti-vps
docker compose exec -T ferramentas sh -c 'python src/kb_migrar.py --origem "$DATABASE_URL" --destino sqlite:////app/data/kb.db'
```
