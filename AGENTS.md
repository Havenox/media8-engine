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
- **Governança `Havenox-PC`:** registrar alterações de infraestrutura/serviço em [`G:\DEV\Havenox-PC`](file:///G:/DEV/Havenox-PC/README.md) (`servicos/media8-engine.md`, `docs/00-save-state.md`, `docs/logs/action-log.md`).
