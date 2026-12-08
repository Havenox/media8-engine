# `media8-engine` — Orquestrador Proprietário, Gateway MCP, `scene-builder` & `GPU Lock`

Motor central da arquitetura **Media8 Studio (`Havenox-PC`)** em `C:\Users\Havenox\aplicacoes\media8-engine\`:

- **Porta:** `0.0.0.0:8780->8780/tcp` (`http://localhost:8780/docs` Swagger · `http://localhost:8780/mcp` Streamable HTTP MCP)
- **Módulos internos:** `gpu-lock`, `wave-cutter` (NVENC + YuNet), `asset-curator` (`sha256` + B-roll slicer NVENC + Contact Sheet), `scene-builder` (3 camadas Padrão Ouro v2 + `brand-kit.json` + preserva `locked`), `qa-gate` (`-14 LUFS` + `portao.py` c/ **RapidOCR CUDA**), `storage-manager` (`HOT` em SSD + `WARM` / `COLD` / `PURGE_TOTAL` em **S3 agnóstico** via `boto3` com validação SHA-256 + `hydrate`) e `mcp-gateway`.

## Operação & Testes
```powershell
docker compose up -d --build
docker exec media8-engine pytest -v
curl.exe -fsS http://localhost:8780/health
```
