# Media8 Engine

O Media8 Engine coordena edição de vídeo, análise de referências, compilação HyperFrames, render, controle de qualidade e arquivamento. O Plano 008 introduziu três perfis versionados — `ref-profile`, `edit-preset` e `Brand-Kit` — e um Skill Registry. A revisão de produção `52686fc` publica 34 tools MCP, tem oito skills instaladas e usa `media8-preset-v1@1.0.0` como padrão.

| Onde começar | Conteúdo |
| --- | --- |
| [Documentação](docs/README.md) | Planos, implantações e relatórios de benchmark |
| [Backlog](docs/backlog.md) | Iniciativas planejadas (`Plano 025` Asset Library/Overlays, `Plano 024` 3D), otimizações (Onda 1 concluída no `Plano 030` / `1.14.0` + Ondas 2–4, `OPT-07`–`OPT-17`) e pendências técnicas |
| [Arquitetura](docs/architecture.md) | Resolução editorial, composição, GPU e armazenamento |
| [REST e MCP](docs/api-and-mcp.md) | Rotas, autenticação e catálogo de tools |
| [Desenvolvimento e deploy](AGENTS.md) | Contratos operacionais e regras de atualização |

### Desenvolvimento local

```powershell
python -m pip install -e ".[dev]"
python -m pytest -v
```

O serviço oferece Swagger em [localhost:8780/docs](http://localhost:8780/docs), saúde em [localhost:8780/health](http://localhost:8780/health) e MCP Streamable HTTP em [localhost:8780/mcp/](http://localhost:8780/mcp/).
