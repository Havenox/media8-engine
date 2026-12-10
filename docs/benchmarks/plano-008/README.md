# Benchmarks do Plano 008

| Relatório | Carga |
| --- | --- |
| [Liquid Glass](liquid-glass.json) | Refração e dois renders `dom-2d` simultâneos no Blue/Green |
| [WebGL Blue/Green](webgl-heavy.json) | Three.js r186 em 320 × 180 no WSL2 |
| [WebGL WSL2](webgl-1080p-scene.json) | Cena real isolada, 1920 × 1080 a 30 fps por 5 s |
| [WebGL Windows](webgl-1080p-windows.json) | Mesma cena, resolução e duração no renderer nativo |
| [Projeto completo Windows](webgl-1080p-windows-full-project.json) | Cópia do projeto real, WebGL e NVENC, 1080 × 1920 a 30 fps |

## Cena curta em 1920 × 1080

| Ambiente | Chromium · encoder · workers | Rodadas (s) | Captura média (ms) | Seek médio (ms) |
| --- | --- | --- | --- | --- |
| WSL2 isolado | `software` · `libx264` · 1 | 141,641 / 139,640 / 137,469 | 939 / 926 / 911 | 858 / 828 / 801 |
| Windows na porta 9847 | `hardware` · `libx264` · 1 | 17,188 / 17,094 / 16,985 | 82 / 83 / 82 | 3 / 2 / 2 |

A cena curta foi 8,17× mais rápida no Windows pela duração média das três rodadas. O Windows atingiu 43,9 MiB de RSS no processo pai, 1.293,5 MiB na árvore e 2.325 MiB de VRAM global, com delta máximo de 422 MiB. O WSL2 atingiu 2.526,7 MiB no ambiente e 853,9 MiB no cgroup do renderer. São escopos distintos de medição de memória.

## Projeto completo no Windows

Uma rodada em 193,172 s (188,344 s no renderer), Chromium `hardware`, `h264_nvenc` e quatro workers efetivos escolhidos pelo renderer. Captura média de 184 ms e seek médio de 7 ms. O backend usou processos em blocos e o payload deixou `encoderWaitAvgMs` sem valor. O MP4 entregue tem vídeo e áudio, com 1.956 frames e duração de 65,221 s.

Em 260 amostras, o RSS atingiu 75,0 MiB no processo pai e 5.724,7 MiB na árvore. O RSS somado pode contar páginas compartilhadas. A VRAM global da RTX 5070 foi de 1.814 MiB na linha de base a 4.578 MiB no pico, delta de 2.764 MiB. O scheduler registrou admissão exclusiva com teto efetivo de 1 e retornou a 2 depois. A cópia foi purgada do SSD e do RustFS. A composição original manteve o manifesto SHA-256 e ambas as rotas de saúde retornaram `ok`.

### Limites

- **VRAM.** A reserva medida de 2.000 MB ficou abaixo do delta observado. Para o perfil pesado no Windows, 3.500 MB é um ponto inicial de calibração com 736 MiB de margem sobre esse delta global. O campo é uma reserva de admissão.
- **RAM.** Os 2.048 MB extras resultam em 2.304 MB de reserva total e ficam abaixo do RSS somado. Para um orçamento baseado na árvore nativa, começar calibrando 6.144 MiB totais (5.888 MB extras sobre 256 MB de base). A métrica de admissão atual precisa ser validada em relação à memória do host Windows antes de aplicar, pois o renderer nativo roda fora do WSL2.
- **Timeout.** Manter 3.600 s. A rodada durou 193,172 s e não mede projetos mais longos. Os limites ativos permanecem como estavam durante o ensaio.
