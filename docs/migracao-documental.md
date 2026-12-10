# Inventário da migração documental

## Migrados para o Media8 Engine

| Origem no Havenox-PC | Destino canônico |
| --- | --- |
| Planos 004, 007 e 008 | [Planos da engine](plans/README.md), com os nomes e a numeração originais |
| Estudos de caso 007, 009, 010 e 013 | [Implantações da engine](implementations/README.md), com os nomes e a numeração originais |
| Registro do Plano 008 em ficha, save-state e log | [Implantação consolidada](implementations/plano-008-implantacao.md), com resumo operacional e ponteiro no host |
| `docs/logs/plano-008-bluegreen/liquid-glass.json` | [Liquid Glass](benchmarks/plano-008/liquid-glass.json) |
| `docs/logs/plano-008-bluegreen/webgl-heavy.json` | [WebGL Blue/Green](benchmarks/plano-008/webgl-heavy.json) |
| `docs/logs/plano-008-bluegreen/webgl-1080p-scene.json` | [Cena 1080p WSL2](benchmarks/plano-008/webgl-1080p-scene.json) |
| `docs/logs/plano-008-bluegreen/webgl-1080p-windows.json` | [Cena 1080p Windows](benchmarks/plano-008/webgl-1080p-windows.json) |

O [ensaio do projeto completo](benchmarks/plano-008/webgl-1080p-windows-full-project.json) foi registrado diretamente na engine.

## Mantidos no Havenox-PC

| Arquivos | Escopo |
| --- | --- |
| Planos 001 e 002 | Auditoria e limpeza do host |
| Planos 003, 005 e 006 | Ecossistema de vídeo, downloader e retenção transversal |
| Estudos 001 e 002 | Auditoria de disco, sessões e apps |
| Estudos 003 e 008 | Implantação e evolução do Background Remover |
| Estudos 004, 005 e 006 | Implantação de HyperFrames, WhisperX e REA-Video |
| Estudos 011 e 012 | Downloader e retenção de satélites |
| `docs/00-save-state.md` e `docs/logs/action-log.md` | Estado operacional da máquina e histórico de ações |
| `README.md`, `AGENTS.md` e `servicos/` | Navegação, regras da máquina e fichas operacionais |

O histórico anterior do host continua no log. Backups, estado de execução, credenciais e projetos reais permanecem nas suas árvores operacionais.
