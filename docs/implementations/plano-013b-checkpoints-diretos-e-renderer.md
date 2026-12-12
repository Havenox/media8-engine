# Plano 013B · Checkpoints diretos e renderer

Execução dos itens 3 e 5 do [Plano 013](../plans/013-render-visual-qa-e-whisperx.md). O piloto aprovou a captura direta para composições elegíveis. Manteve o padrão de quatro workers e a extração amostrada em CPU no portão.

## Caminho do piloto

O wrapper Windows do `hf-renderer` é iniciado pela tarefa `HyperFrames-Renderer-Native`, que chama `renderer/run-native.ps1` e espera o Node executar `entrypoint.mjs`. O wrapper instalado não está num checkout Git. O repositório `hf-studio` contém o Studio, que tem outro ciclo de vida. A revisão do wrapper para o piloto consiste no [patch da entrada nativa](../../scripts/hf_renderer_checkpoints/entrypoint.patch), no [handler](../../scripts/hf_renderer_checkpoints/checkpoint-routes.mjs) e no [worker](../../scripts/hf_renderer_checkpoints/checkpoint-worker.mjs). O [manifesto](../../scripts/hf_renderer_checkpoints/sha256.json) identifica a entrada anterior e os arquivos candidatos.

Aplique o patch com `git apply --check --unidiff-zero` em uma cópia do diretório nativo que passe pelo hash `before`. Aplique com `git apply --unidiff-zero`, copie `checkpoint-routes.mjs`, `checkpoint-worker.mjs` e `checkpoint-preroll.mjs` e confira todos os hashes `after`. O manifesto usa UTF-8 e quebras LF. O backup do diretório nativo usa os hashes binários dos arquivos originais. O wrapper passa a sinalizar `checkpointProtocol: 1` no health.

`scene-compile` escreve `recipe/visual-checkpoints.json` e `recipe/visual-checkpoint-plan.json`. A engine envia o hash da composição, a grade de frames, as janelas e os checkpoints em uma chamada autenticada. O renderer usa a mesma instalação do produtor HyperFrames 0.10.21, o mesmo Chromium em hardware e o pipeline de assets e vídeo do produtor. A saída `png-sequence` usa screenshot de PNG e evita encodar um MP4 intermediário. O worker percorre as janelas por ordem e a engine recebe apenas os PNGs dos checkpoints. A engine valida rótulos, dimensões, frames e payload PNG, monta a folha e confere novamente o hash para registrar a evidência. O modo `full_draft` usa o caminho histórico.

| Complexidade | Pre-roll do piloto | Condição |
|---|---:|---|
| Simples | 0 s | DOM estático |
| Média | 1 s | Câmera, GSAP, vídeo, B-roll e módulos editoriais |
| Complexa | 2 s | WebGL pesado, Three.js ou shader |

O pre-roll respeita o início da cena, com extensão pela cena sobreposta quando a fronteira tem composição simultânea. O planejador funde janelas sobrepostas ou próximas em até 100 ms e alinha os marcadores à grade CFR. Planos ausentes, cenas bloqueadas ou scripts temporais sem comprovação retornam ao modo `full_draft`, assim como composições cujo hash mudou desde a compilação, por exemplo após edição no Studio. Na seleção automática, janelas que cobrem pelo menos 75% da timeline também usam `full_draft`. O lease é mantido até receber confirmação de saída do processo de captura, inclusive após cancelamento ou perda da resposta HTTP. O modo, o motivo de fallback, os frames, as janelas e os tempos estão em `performance`.

## Critérios do piloto visual

A1, A2 e A3 são cópias temporárias dos mesmos fixtures usados no Plano 013/013A. Cada par partilha a mesma compilação e o mesmo hash. Limites de comparação do piloto para PNG direto contra frame de MP4 draft NVENC, após o ajuste de grade: dimensões idênticas, SSIM RGB de pelo menos 0,94, PSNR de pelo menos 35 dB, MAE de até 3 níveis e até 1,5% dos pixels com diferença maior que 12 em algum canal. A conferência lado a lado verifica presença, posição e fase de legenda, vidro, B-roll e geometria 3D. A aceitação também exige A2 pelo menos 25% mais rápido no Visual QA e ganho líquido positivo incluindo o delivery com cache inicialmente frio.

Na sonda inicial, o FFmpeg escolheu o frame 2 no timestamp de 0,074 s, enquanto a primeira política direta escolheu o frame 3. A legenda apareceu em apenas uma imagem e o SSIM foi 0,862. Um teste com seis PNGs consecutivos confirmou o deslocamento, com MAE de 2,28 no frame 2 e de 4,85 no frame 3. O compilador passou a posicionar o marcador de legenda em um frame exato depois da borda de início. A confirmação a 0,100 s alcançou SSIM 0,949 e manteve o texto presente na mesma posição.

| Cena | Checkpoint | Tempo (s) | SSIM RGB | PSNR | MAE | Pixels >12 |
|---|---|---:|---:|---:|---:|---:|
| A1 | Abertura | 0,000 | 0,9560 | 38,96 dB | 2,16 | 0,32% |
| A1 | Legenda | 0,100 | 0,9491 | 38,03 dB | 2,36 | 0,74% |
| A1 | Vidro em movimento | 2,500 | 0,9591 | 39,01 dB | 2,06 | 0,57% |
| A1 | Final | 17,967 | 0,9560 | 39,34 dB | 2,05 | 0,26% |
| A2 | Abertura | 0,000 | 0,9626 | 38,80 dB | 2,16 | 0,63% |
| A2 | Legenda | 42,800 | 0,9697 | 39,98 dB | 1,96 | 0,17% |
| A2 | B-roll | 58,767 | 0,9608 | 39,34 dB | 1,99 | 0,57% |
| A2 | Final | 69,533 | 0,9527 | 39,12 dB | 2,06 | 0,53% |
| A3 | Abertura | 0,000 | 0,9718 | 40,71 dB | 1,80 | 0,16% |
| A3 | WebGL em movimento | 2,500 | 0,9951 | 41,48 dB | 1,74 | 0,27% |
| A3 | Final | 4,967 | 0,9781 | 40,54 dB | 1,83 | 0,13% |

As imagens críticas de legenda, vidro, B-roll e WebGL foram inspecionadas lado a lado. A posição e a fase visual coincidiram. Na repetição final de A1, o draft levou 33,90 s e rasterizou 540 quadros. A captura direta levou 18,37 s, avançou 66 quadros e rasterizou quatro. Em A3, a captura direta levou 27,22 s ante 21,62 s no draft. Com 123 de 150 frames planejados, a regra de cobertura manda a seleção automática para o draft.

O primeiro A2 levou 103,51 s na captura direta e 112,85 s no draft. Os quatro intervalos ainda rasterizavam PNGs completos para o pre-roll. As três janelas maiores gastaram 18,3 s, 15,1 s e 14,0 s em captura, embora cada uma entregasse um só checkpoint. O marcador de B-roll ficou em uma fração de frame (58,750 s), com SSIM 0,887 e 11,81% de pixels acima de 12 níveis de diferença. O compilador passou a alinhar todos os marcadores à grade CFR. O [adaptador de pre-roll](../../scripts/hf_renderer_checkpoints/checkpoint-preroll.mjs) usa o seek e a injeção de mídia do produtor e dispensa a rasterização dos passos intermediários quando não há motion blur ativo. O módulo é carregado só no subprocesso dos checkpoints e exige o SHA-256 da revisão instalada de `frameCapture.js`. O `delivery` continua carregando a biblioteca original.

Na primeira rodada fria do caminho otimizado, o A2 avançou 94 de 2.087 frames e rasterizou quatro. A parede da captura caiu de 110,07 para 63,01 s e a parede combinada de captura e entrega caiu de 225,13 para 175,98 s. A primeira janela de captura pagou 14,65 s de extração de vídeo. Os quatro chunks da entrega seguinte ficaram em 0,80–1,80 s de extração. A extração continuou a ser reaproveitada pelo cache do produtor.

Na revisão final do A2, o ponto de B-roll em 58,766667 s atingiu SSIM 0,9608, PSNR 39,34 dB, MAE 1,99 e 0,57% de pixels acima do limiar. Os quatro pontos de A2 passaram os limites de equivalência. A rodada fria final levou 117,73 s no draft integral e 60,45 s na captura direta.

O H.264 e o AAC de A1 e A3 foram idênticos por SHA-256 dos MP4s e por hashes dos streams decodificados. Os dois MP4s do A2 têm os mesmos codecs, dimensões, FPS, duração e número de frames, com AAC idêntico depois da decodificação. O H.264 variou entre codificações NVENC. A comparação dos 2.087 frames encontrou SSIM médio 0,9981, mínimo 0,9895, PSNR médio de 54,64 dB e mínimo de 47,13 dB. Os limites adicionais para essa comparação quadro a quadro são SSIM mínimo de 0,98 e médio de 0,995 e PSNR mínimo de 45 dB. O portão devolveu os mesmos resultados e 41 ocorrências para as duas entregas de A2.

## Parede medida no A2

As três rodadas incluem a versão otimizada do pre-roll. As duas primeiras ainda usaram o marcador antigo de B-roll. A última confirmou equivalência com a grade corrigida. Os dois modos de cada rodada partiram do mesmo hash e de diretórios de extração vazios. A soma usa os tempos de parede das requisições de captura e de entrega, com aprovação e parecer registrados fora do cronômetro.

| Rodada | QA frio draft → direto | Delivery draft → direto | QA + delivery draft → direto | QA quente draft → direto |
|---|---:|---:|---:|---:|
| 1 | 110,07 → 63,01 s | 115,05 → 112,97 s | 225,13 → 175,98 s | 114,72 → 52,31 s |
| 2 | 112,26 → 62,94 s | 108,46 → 118,08 s | 220,72 → 181,03 s | 101,48 → 53,37 s |
| 3, grade corrigida | 117,73 → 60,45 s | 109,25 → 109,35 s | 226,99 → 169,81 s | 95,92 → 52,73 s |
| Mediana | 112,26 → 62,94 s | 109,25 → 112,97 s | 225,13 → 175,98 s | 101,48 → 52,73 s |

A mediana do Visual QA frio caiu 43,9%, a parede combinada caiu 21,8% e a recaptura quente caiu 48,0%. A fase `delivery` isolada variou em ambos os sentidos e aumentou 3,7 s na mediana do piloto. A última rodada, já com os mesmos quadros confirmados, reduziu a parede combinada em 57,18 s (25,2%).

| Caso | Janelas de frames, fim exclusivo | Avançados / timeline | Rasterizados | Seleção automática |
|---|---|---:|---:|---|
| A1 | `[0,4)`, `[45,76)`, `[509,540)` | 66 / 540 | 4 | Direto |
| A2 | `[0,1)`, `[1254,1285)`, `[1733,1764)`, `[2056,2087)` | 94 / 2.087 | 4 | Direto |
| A3 | `[0,1)`, `[15,76)`, `[89,150)` | 123 / 150 | 3 | Draft por cobertura |

Em A1, abertura e legenda foram atendidas pela mesma janela. Em A2, a primeira janela da rodada final extraiu as fontes em 13,73 s, e as três seguintes usaram o cache em 0,76–0,83 s de extração por janela.

Em outro ensaio, as duas capturas atravessaram uma recompilação que moveu a legenda de 1.240 para 1.258 px e alterou o título. Cada modo levou seu próprio cache da revisão inicial até a recaptura e a entrega. Os hashes das duas revisões são distintos, e cada revisão tem o mesmo hash nos dois modos.

| Modo | QA inicial | QA da revisão | Delivery | Total |
|---|---:|---:|---:|---:|
| Draft integral | 110,67 s | 99,16 s | 108,49 s | 318,32 s |
| Checkpoints diretos | 63,51 s | 49,20 s | 114,40 s | 227,12 s |

O ensaio de duas revisões economizou 91,20 s (28,7%) no total dos três blocos medidos.

## Matriz de workers e cache

O renderer paralelo executa o delivery A2 com Chromium em hardware e NVENC no Windows. Cada combinação faz duas repetições independentes, com cache de extração vazio na primeira passagem e reaproveitado imediatamente na seguinte. O sampler lê a VRAM global e a utilização de GPU, encoder e decoder da RTX 5070. A RAM soma os working sets da árvore Windows do renderer. Os estágios agregam todos os chunks e podem se sobrepor no tempo, inclusive captura e encode no streaming de um único worker. A decisão usa parede ponta a ponta e picos observados, sem somar os estágios para estimar a parede.

| Workers | Cache | Rep. | Parede (s) | Extração Σ (s) | Captura Σ (s) | Encode Σ (s) | RAM (MiB) | VRAM (MiB) | GPU/NVENC/NVDEC pico | CPU acum. (s) |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---|---:|
| 1 | Frio | 1 | 193,06 | 13,65 | 168,16 | 167,43 | 2.384 | 2.782 | 17/5/68% | 489,44 |
| 1 | Frio | 2 | 192,47 | 13,58 | 168,06 | 166,91 | 2.350 | 2.769 | 15/5/68% | 488,61 |
| 1 | Quente | 1 | 178,97 | 0,76 | 168,68 | 167,95 | 2.400 | 2.760 | 10/10/65% | 370,63 |
| 1 | Quente | 2 | 180,40 | 0,75 | 168,50 | 167,87 | 2.528 | 2.757 | 19/5/74% | 375,20 |
| 2 | Frio | 1 | 140,14 | 14,96 | 186,75 | 24,96 | 3.506 | 3.177 | 22/32/84% | 547,41 |
| 2 | Frio | 2 | 137,49 | 14,99 | 187,26 | 24,87 | 3.452 | 3.200 | 23/40/88% | 550,80 |
| 2 | Quente | 1 | 128,09 | 1,88 | 189,57 | 24,82 | 3.615 | 3.182 | 12/46/81% | 434,59 |
| 2 | Quente | 2 | 123,74 | 1,70 | 184,45 | 25,45 | 3.606 | 3.185 | 16/42/85% | 423,92 |
| 4 | Frio | 1 | 108,98 | 22,32 | 221,82 | 28,82 | 6.637 | 4.345 | 19/29/91% | 675,55 |
| 4 | Frio | 2 | 108,83 | 21,23 | 234,76 | 29,86 | 6.330 | 4.284 | 21/39/89% | 676,88 |
| 4 | Quente | 1 | 95,96 | 7,25 | 226,55 | 28,80 | 6.417 | 4.373 | 20/36/92% | 548,94 |
| 4 | Quente | 2 | 95,90 | 5,31 | 227,18 | 28,66 | 6.513 | 4.232 | 19/41/88% | 546,42 |

**Workers e cache.** Mantém-se o máximo padrão de 4 chunks para composições elegíveis. Quatro workers foram mais rápidos a frio e a quente nas duas repetições, com pico de 6.637 MiB de RAM da árvore e 4.373 MiB de VRAM global. O cache reduziu a parede mediana em cerca de 13 s nos três níveis. Mantém-se o cache de extração por asset e a estratégia de aquecimento do primeiro chunk. O ensaio calibrou um único job A2 por vez. As reservas do scheduler e a admissão WebGL permanecem com os limites atuais.

| Captura final | RSS pico draft → direto | VRAM global pico draft → direto | CPU acum. draft → direto |
|---|---:|---:|---:|
| A1 | 4.565 → 959 MiB | 3.242 → 2.184 MiB | 97,08 → 32,59 s |
| A2 | 6.331 → 2.140 MiB | 4.562 → 2.405 MiB | 639,11 → 203,41 s |
| A3 | 1.106 → 1.263 MiB | 2.618 → 2.301 MiB | 18,34 → 21,97 s |

## Liberação de recursos

O cancelamento real interrompeu A2 com Chromium ativo. A árvore do renderer passou de zero para nove filhos e voltou a zero. O job chegou a `cancelled`, o diretório do worker foi removido e um lease de `media8-qa` foi concedido 2,04 s após o pedido de cancelamento. A VRAM global foi de 1.828 MiB antes, 1.839 MiB no momento do cancelamento e 1.824 MiB após a drenagem. Os testes do endpoint cobriram também erro de abertura pelo produtor e liberação dos dois semáforos. Os testes da engine cobriram cancelamento repetido, falha HTTP e confirmação de saída do worker ausente na resposta.

## NVDEC na extração amostrada do portão

O piloto alternou CPU e NVDEC com o mesmo filtro de amostragem a 3 fps. O caminho CUDA exigiu quadros em memória da GPU e transferência explícita para `nv12` antes dos filtros e do JPEG, sem fallback de decoder. HEVC e AV1 foram derivados em 8 bits do fixture A1. Todos os JPEGs amostrados coincidiram byte a byte. O portão preservou a aprovação de A1 e A3 e a reprovação do A2 original com 41 ocorrências.

| Fixture | Frames exatos | Extração CPU → NVDEC | Parede CPU → NVDEC | Ocorrências |
|---|---:|---:|---:|---:|
| A1 H.264 | 54/54 | 0,60 → 0,76 s | 9,21 → 9,34 s | 0 |
| A2 H.264 | 209/209 | 1,92 → 1,93 s | 35,98 → 35,49 s | 41 |
| A3 H.264 | 15/15 | 0,15 → 0,48 s | 3,12 → 3,47 s | 0 |
| A1 HEVC 8-bit | 54/54 | 0,94 → 0,74 s | 11,30 → 10,91 s | 0 |
| A1 AV1 8-bit | 54/54 | 2,68 → 1,06 s | 16,07 → 14,28 s | 0 |

A primeira medição CPU de A1 incluiu o aquecimento das sessões OCR e levou 68,40 s. A tabela usa as duas medições CPU aquecidas de A1 e a mediana de três medições por braço nos demais casos. O H.264 perdeu parede em A1 e A3 e ficou praticamente empatado na extração de A2. O ganho AV1 se repete no mesmo derivado curto. A amostra não comprova a mesma vantagem em entregas AV1 variadas ou pressão aceitável sob os limites do scheduler. **No-Go para NVDEC no portão.** A extração amostrada continua em CPU. O OCR, o encoder e os caminhos de GPU já configurados seguem suas próprias políticas.

## Promoção e comutação

O gate aprovou a captura direta. O teste com o parâmetro omitido usou `direct_checkpoints` no A1 e `full_draft` no A3, neste com motivo `checkpoint_windows_cover_timeline`. O modo explícito `full_draft` permanece acessível. A promoção passou de `1.2.0` para `1.3.0` pelo novo parâmetro HTTP retrocompatível. A versão mínima do cliente continua `1.0.0` e o cliente instalado `1.1.1` passou no check com 6/6 satélites.

A engine `1.3.0` atende na porta `8780` na revisão `a99f180`. O wrapper ativo na porta `9847` veio de `95ccf2a`, expõe `checkpointProtocol: 1` e seus quatro arquivos foram conferidos contra o manifesto. A produção usa `VISUAL_QA_CAPTURE_MODE=direct_checkpoints`, 9.500 MB de orçamento de VRAM, 13.500 MB de RAM, adicional WebGL de 1.500 MB de VRAM e 2.048 MB de RAM e timeout WebGL de 3.600 s. O Studio e os demais serviços mantiveram IDs e horários de início.

O backup pré-comutação está em `C:\Users\Havenox\backups\media8\plano-013b-20261212-021723`. Inclui estado e `.env` da engine, árvore e configuração do renderer, XML da tarefa e 8.473 checksums verificados. O ponto anterior do checkout da engine é `b7bfb05`; a imagem anterior está em `m8-media8-engine:rollback-pre-plano013b`.

Na primeira comutação, o shell Linux rejeitou o comando de teste multilinha com CRLF. A reversão automática restaurou a engine `1.2.0` e o wrapper anterior, ambos com health saudável. A segunda comutação normalizou as quebras de linha do comando. O `pytest -v` passou com 127 testes em estado temporário tanto no candidato isolado quanto no container de produção. O renderer passou três testes Node, incluindo liberação de vagas e arquivos em falha do produtor instalado. O `m8.py check` confirmou 6/6 satélites.

## Procedimento de reversão da comutação

1. Confirmar ociosidade de `:9847` e da fila na engine. Parar somente o container `media8-engine`. Identificar o PID do listener `:9847`, validar que é o `node.exe entrypoint.mjs` e encerrar somente esse processo e sua tarefa nativa quando ela estiver em execução.
2. Restaurar `renderer/entrypoint.mjs` do backup, comparar seu SHA-256 e remover os arquivos de checkpoint introduzidos pela versão candidata após verificar que correspondem ao manifesto. Se a configuração do renderer tiver mudado na comutação, restaurar e verificar a cópia de `.env` do HyperFrames.
3. Acionar `Start-ScheduledTask -TaskName HyperFrames-Renderer-Native` e verificar a porta 9847. No clone da engine, retornar ao commit de runtime anterior registrado no backup e recriar somente `media8-engine` com `--no-deps`, usando a tag `m8-media8-engine:rollback-pre-plano013b` se for necessário restaurar a imagem.
4. Conferir a versão da engine, `PRAGMA quick_check`, a contagem de jobs e `m8.py check`. O backup do SQLite fica disponível para contingência se o banco ativo estiver corrompido.

## Auditoria de integridade e purga

| Item | Antes | Depois |
|---|---|---|
| Projetos | 158, com 11.184 entradas inventariadas | 158, mesma assinatura de caminhos, tamanhos e mtimes |
| Biblioteca | 4.717 entradas de `ref-profile` e 35 de `Brand-Kit` | Mesmas assinaturas dos dois inventários |
| SQLite | 628 jobs, `quick_check=ok` | Mesmos IDs e dump lógico, `quick_check=ok` |
| RustFS | WARM 1.679 objetos em 24 prefixos, COLD vazio | Mesmas chaves, tamanhos e ETags |
| Docker | 10 containers | 10, com IDs, horários e reinícios idênticos nos nove fora da comutação |
| Renderer nativo | PID 15912 | PID 79548, health `ok`, protocolo 1 |
| Temporários do piloto | Nenhum | Nenhum container, rede, volume, imagem ou listener temporário |
| Espaço livre em C: | 103.421.157.376 bytes | 96.824.000.512 bytes |
| Espaço livre em D: | 378.957.058.048 bytes | 374.410.600.448 bytes |
| Espaço livre em G: | 28.334.870.528 bytes | 28.334.596.096 bytes |

Foram removidos 71.487 arquivos, somando 51.657.138.474 bytes no inventário da pasta isolada. A junction de dependências foi retirada separadamente e o `node_modules` de produção continuou acessível. As portas 19847 e 19880 ficaram sem listener e os dois healths de produção responderam depois da purga. O backup de rollback foi retido no local indicado acima. A verificação de resíduos usa a existência dos recursos e as assinaturas do inventário, pois o espaço livre também varia por outros usos do host.

A auditoria dos 28 documentos técnicos e operacionais conferiu 281 links locais, sem links quebrados.
