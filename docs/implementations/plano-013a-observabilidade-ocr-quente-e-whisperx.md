# Plano 013A · Observabilidade, OCR quente e WhisperX

O recorte implementa os itens 1, 2 e 4 do [Plano 013](../plans/013-render-visual-qa-e-whisperx.md). Checkpoints diretos da composição e os ensaios de workers, NVDEC e cache do renderer pertencem ao Plano 013B.

## Primeira inferência do portão

A instrumentação isolada envolveu `onnxruntime.InferenceSession.run` de cada modelo, o construtor das sessões e o carregamento de RapidOCR. A mesma imagem extraída de uma cópia real permaneceu fixa nas rodadas comparativas. Os tempos são de parede na RTX 5070.

| Configuração | Primeira imagem (s) | Detector, classificador e reconhecedor ONNX (s) | Demais imagens (s) |
|---|---:|---:|---:|
| Padrão, processo e cache CUDA novos | 63,79 | 57,65 / 3,67 / 2,28 | 0,070–0,081 |
| Busca de convolução `HEURISTIC`, cache novo | 62,78 | 57,45 / 3,23 / 1,98 | 0,070–0,120 |
| Uma thread intra/inter-op, cache novo | 62,29 | 56,70 / 3,26 / 2,23 | 0,066–0,072 |
| Cache CUDA compartilhado, primeira população | 61,61 | 56,15 / 3,27 / 2,08 | 0,070–0,078 |
| Mesmo cache, segundo processo | 10,10 | 6,25 / 2,19 / 1,55 | 0,072–0,097 |
| Mesmo cache, terceiro processo | 3,55 | 2,45 / 0,61 / 0,40 | 0,072–0,099 |

Com cache novo, os imports levaram 0,47 s e a construção das três sessões somou 1,16 s. O cache compartilhado cresceu de 147.143.142 para 207.129.878 bytes. Trocar algoritmo de busca ou threads só deslocou segundos, enquanto reutilizar o cache reduziu o intervalo de 61,61 para 3,55 s em processos distintos. O custo dominante é a compilação CUDA que ocorre no primeiro `Run` quando o cache de kernels ainda está frio. Existe um custo residual de primeiro uso mesmo com cache no disco.

O perfil ONNX de quatro imagens registrou 1.312 eventos de operador CUDA no detector e 716 no classificador. No reconhecedor, registrou 1.376 CUDA e 48 CPU. Os eventos CPU do reconhecedor somaram 0,322 ms. A execução em CPU observada nesse perfil não explica dezenas de segundos. O processo do portão preserva as opções originais de RapidOCR e usa o cache CUDA limitado a 1.024 MiB sob `STATE_DIR/ocr-cuda-cache`.

## Ciclo de vida e protocolo interno

O disparo FIFO ocorre sob lease gerenciado. O próximo serviço pode entrar na fila durante uma chamada ativa. O dispatcher termina a chamada em curso, interrompe novos despachos, espera a saída do subprocesso e só então cede a GPU. Se não houver concorrência, mantém a janela até o TTL. A QA usa o mesmo `portao.py` em um subprocesso serial e todas as decisões continuam mirando o MP4 da entrega. A saída JSON do portão tem tempos do primeiro frame, p50/p95 dos seguintes, tempos de modelos, preparação e caixas, provider selecionado e RSS do processo. [Executor de QA](../../src/media8_engine/qa_gate.py) · [Helpers](../../vendor_helpers/portao_worker.py)

O repositório upstream WhisperX encontrado no host fornece o modelo de inferência. A adaptação `whisperx_svc` instalada em `:8770` possui ciclo de versão próprio e não tem checkout Git em `G:\DEV\Media8`. A engine versiona o patch e os hashes de entrada e saída dessa adaptação. Nas rotas internas, a engine abre uma sessão autenticada com um UUID, passa `X-GPU-Session` na submissão e consulta o estado do arquivo. A descarga revoga a sessão, encerra o processo por `join`, confirma seu `exitcode` e purga jobs descartados daquela sessão. A engine retém o lease se o satélite ainda não puder confirmar a saída. [Patch do satélite](../../scripts/whisperx_session/gpu-session.patch) · [Manifesto SHA-256](../../scripts/whisperx_session/sha256.json)

## Medições e promoção

Cada fixture foi recompilado e renderizado em ambiente isolado na RTX 5070. Os ensaios frios abrem um subprocesso por chamada com o portão anterior e permitem a população natural do cache em disco. Os ensaios quentes registram cinco chamadas após uma chamada inicial de preparação e mantêm o mesmo subprocesso sob lease. As chamadas usam uma cópia nova do mesmo MP4 para manter a comparação de loudness equivalente. P95 usa posição `ceil(0,95 × N)` da amostra ordenada. O oráculo compara desfecho, mensagens, caixas, alertas, texto, áudio, silêncio e quadros pretos.

| Fixture | Frio (s), cinco rodadas | Quente (s), cinco rodadas | Frio p50/p95 (s) | Quente p50/p95 (s) | Oráculo |
|---|---|---|---:|---:|---|
| A1 · 18 s, vertical com vidro e legenda | 73,23 / 21,72 / 15,13 / 15,40 / 15,19 | 9,69 / 9,81 / 10,05 / 9,86 / 9,93 | 15,40 / 73,23 | 9,86 / 10,05 | Aprovado, 0 falhas |
| A2 · 69,56 s, cópia de receita de produção | 46,69 / 49,50 / 47,95 / 48,44 / 48,28 | 43,77 / 43,23 / 44,11 / 43,52 / 42,84 | 48,28 / 49,50 | 43,52 / 44,11 | Reprovado, 41 falhas, incluindo 40 de texto. Caixas e desfecho equivalentes |
| A3 · 5 s, WebGL vertical | 8,33 / 8,10 / 8,20 / 8,03 / 8,21 | 3,68 / 3,61 / 3,61 / 3,74 / 3,73 | 8,20 / 8,33 | 3,68 / 3,74 | Aprovado, 0 falhas |
| **Conjunto fixo** | **15 chamadas** | **15 chamadas** | **15,40 / 73,23** | **9,86 / 44,11** | **Todas as comparações equivalentes** |

O p95 do conjunto caiu **39,8%**. A2 melhorou **10,9%** no p95 individual. Nos jobs quentes do A2 ainda há 209 imagens para conferir, além da normalização da faixa de áudio. Os picos incrementais do candidato sobre o cgroup e a GPU de base foram 1.792 MiB de RAM e 1.730 MiB de VRAM. A reserva de `media8-qa` é de 2.800 MiB de RAM e 2.200 MiB de VRAM. Na preempção real da janela OCR pelo lease `hf-renderer`, o worker saiu com código 0, a confirmação de saída tomou **0,214 s** e a VRAM global caiu de **2.561 para 1.740 MiB** antes do início de trabalho no outro lease.

No replay dos payloads reais dos três renders, nove pares de 700 repetições mediram **14,85 µs** adicionais por render para filtrar e serializar a telemetria SSE. O replay cobre a extração e serialização na engine. O custo de OCR e de transcrição é medido separadamente com a instrumentação alternada sobre o mesmo material.

### Controles do WhisperX

Os dois controles usaram o wrapper de produção anterior, a mesma imagem de inferência e 30 cortes distintos em PT-BR, de 23,34 a 45,00 s. A variante de recarga limpa ASR e alinhamento após cada corte. A variante de cache usa o `ModelCache` existente. Os 30 resultados dos dois controles coincidiram exatamente em texto, palavras, segmentos, timestamps e scores. Os tempos abaixo medem a parede da função WhisperX, incluindo preparo de áudio e inferência, sem incluir espera HTTP ou importação inicial do Python.

| Cortes | Recarga por arquivo (s) | Cache existente (s) | Economia do cache |
|---:|---:|---:|---:|
| 10 | 49,92 | 36,47 | 13,45 s · 26,9% |
| 30 | 119,01 | 66,85 | 52,16 s · 43,8% |

A produção permanece em 1.1.0 até o aceite dos ensaios do item 013A.
