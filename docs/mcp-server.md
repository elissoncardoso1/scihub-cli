# Servidor MCP do Sci-Hub CLI

O `scihub-mcp` expõe toda a pipeline de download de artigos do Sci-Hub CLI como
um servidor [Model Context Protocol (MCP)](https://modelcontextprotocol.io). Com
ele, qualquer host MCP — Claude Desktop, Claude Code, Cursor, VS Code/Copilot,
Codex CLI, Gemini CLI e ChatGPT — consegue extrair DOIs, baixar lotes, acionar
o fallback de navegador e conferir os arquivos baixados, sem nunca tocar em
linha de comando.

O protocolo é agnóstico de modelo: a compatibilidade é com os **hosts**, não
com um modelo específico. O mesmo servidor atende a todos; o que muda entre
eles é apenas o transporte e o formato do arquivo de configuração.

---

## Instalação

### 1. Sem clonar nada (recomendado)

Qualquer host MCP resolve, instala as dependências e sobe o servidor sozinho a
partir do GitHub. O primeiro uso demora ~10s (baixa e compila); depois vem do
cache.

```bash
uvx --from "scihub-cli[mcp] @ git+https://github.com/elissoncardoso1/scihub-cli.git" scihub-mcp
```

> ⚠️ **Não** aponte para o PyPI: o `scihub-cli` publicado lá é o upstream, que
> ainda não tem os extras. Use o fork via `git+` (acima) ou clone + `pip`.

### 2. Com clone do repositório

```bash
git clone https://github.com/elissoncardoso1/scihub-cli.git
pip install "scihub-cli[mcp]"
scihub-mcp            # servidor MCP (stdio)
scihub-fallback LISTA.txt -o PASTA   # fallback de navegador fora do MCP
```

### Extras opcionais

| Extra | Inclui | Quando usar |
| --- | --- | --- |
| `[mcp]` | SDK do MCP (`mcp<2`) + PyMuPDF | obrigatório para o servidor e o `verificar` |
| `[browser]` | playwright | habilita o `fallback_navegador` (usa o Chrome do sistema) |

Instalação completa (servidor + fallback):

```bash
pip install "scihub-cli[mcp,browser]"
```

Se o `[browser]` não estiver instalado, o tool `fallback_navegador` responde
sozinho com a instrução de instalação, em vez de falhar silenciosamente.

---

## Configuração das APIs de acesso aberto

Fontes sancionadas e gratuitas, configuradas uma única vez em
`~/.scihub-cli/config.json` (permissões 600, gravadas pelo próprio CLI):

```bash
# jeito direto: editar ~/.scihub-cli/config.json mantendo as outras chaves
{ "email": "seu@email.com" }

# ou o flag --email, que só existe dentro de uma rodada com lote
# (sozinho ele falha com "the following arguments are required: input_file"):
scihub-cli lote-de-dois.txt --email seu@email.com
```

| Chave do config | Efeito | Custo |
| --- | --- | --- |
| `email` | habilita o **Unpaywall** (a API exige `?email=`, sem ela responde 422 e a fonte fica de fora da cadeia) e entra como `mailto=` nas chamadas de **Crossref** e **OpenAlex** (polite pool) | grátis |
| `core_api_key` | habilita o **CORE** quando a rodada usa `--enable-core`; sem chave a API funciona com cota menor (5 req/10 s) | grátis |
| `openalex_api_key` | chave do OpenAlex (opcional; sem ela também funciona) | grátis |

Sem `email` configurado o log avisa `No email configured; Unpaywall will be
disabled for this run` e a cadeia perde uma fonte importante — principalmente
para DOIs ≥2022, que os espelhos do Sci-Hub não indexam.

---

## As 4 ferramentas

| Ferramenta | Propósito |
| --- | --- |
| `extrair_dois_csv` | Extrai DOIs de um CSV estilo export Scopus |
| `baixar_batch` | Roda o downloader em lote (Sci-Hub apenas, por padrão) |
| `fallback_navegador` | Re-tentativa por navegador real para DOIs que o CLI não achou |
| `verificar` | Mapeia os PDFs baixados de volta aos DOIs (checa o DOI nas 2 primeiras páginas) |

### `extrair_dois_csv(csv_path, doi_col="DOI")`

Lê um CSV (células com citação longa e abstracts multi-parágrafo são tratadas
corretamente via `DictReader`) e devolve:

```json
{ "total_rows": 10, "dois": ["10.1002/jaba.908", "..."], "sem_doi": ["linha 3: EID=..."],
  "coluna_ausente": false, "colunas_disponiveis": ["DOI", "EID", "Title"] }
```

DOIs duplicados são removidos preservando a ordem; linhas sem DOI mas com EID
são reportadas, nunca descartadas em silêncio. Coluna errada responde
`coluna_ausente=true` com `colunas_disponiveis` — nunca uma lista vazia
silenciosa.

### `baixar_batch(dois, outdir, only_scihub=false, timeout_s=240)`

`dois` é texto simples: um DOI por linha, ou separados por vírgula/espaço.
É texto (e não lista) porque hosts MCP que repassam a chamada como JSON livre
embrulham o array em `{"item": [...]}` e o rejeitam antes da execução.

Executa o downloader. Por padrão `only_scihub=false` roda a cadeia completa de
acesso aberto (Unpaywall, OpenAlex, Europe PMC, arXiv…, com Sci-Hub no fim),
que custa 60–90s por DOI sem cópia OA. `only_scihub=true` restringe aos
espelhos do Sci-Hub — ~10s por lote, mas cobre só o que os espelhos indexaram
(~até 2021): em medição de 2026-11-05, 5 DOIs ≥2022 de 5 editoras deram 0/5
nesse modo e 1/5 (OA) no modo completo. Limite por chamada: 25–30 DOIs e
`timeout_s<=240` (hosts MCP cortam em 300s; acima disso a chamada é derrubada
e o processo continua órfão).

Retorno JSON estruturado — nunca o log cru:

```json
{ "exit_code": 1, "obtidos": ["10.1901/jaba.2012.45-721"],
  "falhas": { "10.1002/wps.20267": "fonte_sem_pdf" },
  "report": ".../download-report.json", "outdir": "..." }
```

Classes de falha e o próximo passo: `indisponivel_oa` (a cadeia completa já
esgotou as fontes sancionadas — paywall sem cópia OA; **não repita** a
chamada, use rota de repositório ou acesso manual), `fonte_sem_pdf` (só
aparece com `only_scihub=true`: refaça com a cadeia completa), `gate_403`
(publisher
bloqueou — use rota de repositório/OA), `registro_ausente` (o espelho serviu o
folheto placeholder), `conteudo_divergente` (o PDF não confere com o DOI/título
nas 2 primeiras páginas e foi descartado), `resposta_nao_pdf`, `timeout`,
`erro`. Detalhes de cada falha ficam em `download-report.json`.

### `fallback_navegador(dois, outdir, timeout_s=240)`

`dois` é texto simples: um DOI por linha, ou separados por vírgula/espaço.

Para o que o CLI não obtém, abre mirror/Sci-Net/publisher no Chrome do sistema
(perfil persistente em `~/.scihub-cli/browser-profile`), resolve páginas
protegidas por desafio (ALTCHA/Cloudflare) e — antes de gravar qualquer arquivo
— **vincula o PDF ao DOI pedido** (guarda contra o mirror devolver outro
artigo). Requer `[browser]`.

Limite: 4–5 DOIs por chamada (a chamada é bloqueante e o host corta em 300s) —
acima disso, um DOI por vez. Retorno JSON:
`{"exit_code", "obtidos": N, "falhas": {doi: status}, "relatorio": ...}`,
com o detalhe por item em `relatorio_fallback.json`.

### `verificar(outdir, dois="")`

`dois` é texto simples: um DOI por linha, ou separados por vírgula/espaço.
Vazio deriva a lista dos nomes de arquivo em `outdir`.

Abre cada PDF com PyMuPDF e confere se o DOI aparece nas duas primeiras páginas.
Devolve a contabilidade final:

```json
{ "obtidos": {"10.1002/jaba.908": "10.1002_jaba.908.pdf"},
  "invalidos": {}, "erros": {}, "ausentes": ["10.1080/..."] }
```

`dois` vazio = deriva a lista dos arquivos da pasta.

---

## Transportes

O mesmo núcleo é exposto em dois transportes:

### stdio (padrão)

O transporte de todo host local/desktop (Claude Desktop, Claude Code, Cursor,
VS Code, Codex, Gemini CLI…). O cliente inicia o servidor como subprocesso e
fala JSON-RPC pelo stdout.

### streamable-http

Para hosts que só aceitam servidor **remoto** (ChatGPT em developer mode e os
conectores do Claude.ai):

```bash
scihub-mcp --transport streamable-http            # 127.0.0.1:8000/mcp
scihub-mcp --transport streamable-http --host 0.0.0.0 --port 8123
# ou via variáveis: MCP_TRANSPORT, MCP_HOST, MCP_PORT
```

Qualquer exposição pública exige um proxy reverso TLS na frente. Para
deployment multiusuário real, a spec prevê OAuth 2.1 — fora do escopo de um
servidor local/uso próprio.

---

## Configuração por host

Mesmo servidor, formato de arquivo diferente. (Caminhos e chaves mudam com o
tempo — confira a documentação atual de cada host.)

```jsonc
// Claude Desktop: claude_desktop_config.json | Cursor: .cursor/mcp.json
// Gemini CLI: settings.json | Windsurf: mcp_config.json
{ "mcpServers": { "scihub": { "command": "uvx", "args": [
  "--from", "scihub-cli[mcp] @ git+https://github.com/elissoncardoso1/scihub-cli.git", "scihub-mcp" ] } } }
```

```jsonc
// VS Code / Copilot: .vscode/mcp.json  (a chave é "servers", não "mcpServers")
{ "servers": { "scihub": { "type": "stdio", "command": "uvx", "args": [
  "--from", "scihub-cli[mcp] @ git+https://github.com/elissoncardoso1/scihub-cli.git", "scihub-mcp" ] } } }
```

```toml
# Codex CLI: ~/.codex/config.toml
[mcp_servers.scihub]
command = "uvx"
args = ["--from", "scihub-cli[mcp] @ git+https://github.com/elissoncardoso1/scihub-cli.git", "scihub-mcp"]
```

```bash
# Claude Code
claude mcp add scihub -- uvx --from "scihub-cli[mcp] @ git+https://github.com/elissoncardoso1/scihub-cli.git" scihub-mcp
```

```bash
# Mistral Vibe: registra servidor stdio local em ~/.vibe/config.toml
vibe mcp add scihub --transport stdio --command uvx \
  --arg=--from \
  --arg="scihub-cli[mcp] @ git+https://github.com/elissoncardoso1/scihub-cli.git" \
  --arg=scihub-mcp
```

```toml
# Equivalente manual no ~/.vibe/config.toml
[[mcp_servers]]
name = "scihub"
transport = "stdio"
command = "uvx"
args = ["--from", "scihub-cli[mcp] @ git+https://github.com/elissoncardoso1/scihub-cli.git", "scihub-mcp"]
```

Mistral Work e AI Studio aceitam apenas servidor **remoto**: use o endpoint
streamable-http (`vibe mcp add scihub --url https://seu-host/mcp --transport
streamable-http`) atrás de um proxy TLS.

ChatGPT e Claude.ai aceitam apenas servidor **remoto**: rode
`scihub-mcp --transport streamable-http` atrás de um proxy TLS e informe ao
host a URL HTTPS do `/mcp`.

---

## Compatibilidade garantida

- **Schemas portáteis**: todo `inputSchema` é `type: object` com propriedades
  explícitas, sem `anyOf`/`oneOf`/`$ref`/`patternProperties` (o que quebra
  hosts que validam JSON Schema estritamente, como OpenAI e Gemini). Um teste
  de regressão (`test_schemas_are_portable`) falha se isso regredir.
- **Nomes válidos**: `[a-zA-Z0-9_-]{1,64}`, sem pontos ou espaços.
- **Disciplina de stdio**: JSON-RPC só no stdout; logs no stderr. As tools que
  chamam o pacote usam `sys.executable -m`, nunca `which uv` nem cwd presumido.
- **Sem segredos no código**: tudo que for sensível vem por variável de
  ambiente.

---

## Nota legal

O downloader é baseado no Sci-Hub e em fontes de acesso aberto. O uso é
direcionado à biblioteca de pesquisa do próprio usuário. Verifique os termos e
a legislação aplicável ao seu caso antes de usar em contexto institucional.

---

## Contato

Dúvidas, problemas ou sugestões: **[pontobhv@proton.me](mailto:pontobhv@proton.me)**
