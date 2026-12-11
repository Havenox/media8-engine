# Instruções de Desenvolvimento e Deploy — `media8-engine`

## 1. Papel dos Dois Diretórios
- **Desenvolvimento (`G:\DEV\Media8\media8-engine`):** repositório oficial de desenvolvimento (`git@github.com:Havenox/media8-engine.git`, branch `main`). Toda edição de código, criação de testes (`tests/`), `git commit` e `git push` acontecem **aqui**.
- **Produção (`C:\Users\Havenox\aplicacoes\media8-engine`):** clone de produção conectado à RTX 5070 (`:8780`) e `D:\M8StudioData`, mantendo `.env`, `data/jobs/` e `data/state/` exclusivamente locais (ignorados pelo `.gitignore`).

## 2. Regras de Ouro de Deploy (`C:\Users\Havenox\aplicacoes\media8-engine`)
1. **Nunca edite código fonte diretamente dentro de `C:\Users\Havenox\aplicacoes\media8-engine\`** — qualquer ajuste passa por commit + push aqui e **`git pull --ff-only`** lá.
2. **Nunca versione `.env` nem dados reais (`data/state/*`, `data/jobs/*`).** Qualquer nova variável vai primeiro em `.env.example` e `src/media8_engine/config.py`.
3. **Atualizando a produção:**
   ```powershell
   Push-Location C:\Users\Havenox\aplicacoes\media8-engine
   git pull --ff-only
   # Se mudou apenas src/ ou vendor_helpers/:
   docker compose up -d --no-deps --force-recreate media8-engine
   # Se mudou Dockerfile ou pyproject.toml:
   docker compose up -d --build
   Pop-Location
   ```
4. **Validação pós-deploy:** `docker exec media8-engine pytest -v` e `curl.exe -fsS http://localhost:8780/health`.

## 3. Contratos Arquiteturais Inegociáveis
- **GPU Lock (`gpu-lock`):** nunca concorrer na RTX 5070 (12 GB VRAM) entre `bgremover` (`:8765`), `whisperx` (`:8770`), `rea-video` (`:8785`), `hf-renderer` (`:9847`) e `qa-gate`.
- **Storage S3 Agnóstico (`S3_*`):** usar apenas variáveis `S3_*` (`boto3` SigV4); mover e apagar origem **somente** após validação de contagem, tamanho e SHA-256 no destino.
- **Padrão Ouro v2 (`scene-builder`):** preservar cenas marcadas `"locked": true` editadas no `hf-studio` (`:3010`).

## 4. Documentação canônica

A [documentação técnica da engine](docs/README.md), incluindo arquitetura, API e MCP, planos, estudos de caso, benchmarks e changelog, pertence a `G:\DEV\Media8\media8-engine\docs\`.

Registre no [Havenox-PC](../../Havenox-PC/README.md) apenas a operação do host: portas, containers, volumes, variáveis de ambiente, backups, save-state e uma entrada resumida em `docs/logs/action-log.md`. Inclua um link para a revisão ou o documento canônico na engine.

## 5. GPU / CUDA / NVENC FIRST

Use GPU/CUDA/NVENC em mídia e IA elegíveis. Execute H.264 com NVENC primeiro e registre `encoder_used` e `gpu_fallback_reason` ao recorrer à CPU. Reserve o pool do scheduler para a operação elegível. Preserve cópia ou remux quando a mídia já atender aos requisitos e mantenha os codecs que preservam alpha.

## Escopo do pedido e aprovação

Em workspaces e projetos da Media8, aplique as regras deste repositório e da skill `editar-video-m8` antes do modo automático da skill genérica `editor-video`.

1. **Investigar ou diagnosticar.** Trabalhe em leitura. Entregue o diagnóstico e aguarde a decisão do editor. Preserve a receita e o HTML, sem compilar ou renderizar.
2. **Editar, corrigir ou ajustar.** Atualize a receita, use `scene-compile` para recompilar, rode Visual QA e entregue o link do HyperFrames Studio com a revisão e o `composition_hash`. Pare até o editor se pronunciar. As edições passam pela receita e pelo compilador.
3. **Aprovar após revisão.** Quando o editor disser “aprovado, pode renderizar”, registre a nota do aval com `m8_project_approve` ou `m8.py approve <slug> --hash <hash-revisado> --note "Aval do editor"` e só então execute o render `delivery`. Reconheça alertas de QA explícitos com `--acknowledge-qa-warnings` apenas quando o editor os aceitar.
4. **Editar e renderizar no mesmo pedido.** Com autorização explícita do editor no prompt inicial, use `visual_qa_mode=autopilot`, `autopilot_authorized=true` e `authorization_note` registrando o aval. Conclua Visual QA para o hash atual antes de renderizar.

## SemVer e publicação

Use `PATCH` para correções, documentação e ajustes internos. Use `MINOR` para rotas ou funcionalidades retrocompatíveis. Use `MAJOR` para quebras de contrato. Publique a engine primeiro. O `min_server_version` do cliente deve ser menor ou igual ao `engine_version` que já responde em `GET http://localhost:8780/health` antes de publicar o cliente em `main`.
