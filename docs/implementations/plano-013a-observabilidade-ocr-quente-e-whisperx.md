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

| Caminho | Mediana sem instrumentação | Mediana com instrumentação | Variação observada |
|---|---:|---:|---:|
| QA técnica A3, cinco chamadas por variante | 3,8506 s | 3,8221 s | −0,74% |
| WhisperX quente, cinco chamadas por variante | 1,7020 s | 1,6871 s | −0,87% |
| Render, replay da etapa de filtragem e JSON | 41,91 µs | 56,75 µs | +14,85 µs por payload |

As diferenças de parede negativas estão na variação entre rodadas. O critério de promoção mede o custo da instrumentação, sem contabilizar o ganho separado do cache e da janela residente. A etapa de render foi medida por replay dos payloads da execução real, com o tempo da mídia medido separadamente.

### Controles do WhisperX

Os dois controles usaram o wrapper de produção anterior, a mesma imagem de inferência e 30 cortes distintos em PT-BR, de 23,34 a 45,00 s. A variante de recarga limpa ASR e alinhamento após cada corte. A variante de cache usa o `ModelCache` existente. Os 30 resultados dos dois controles coincidiram exatamente em texto, palavras, segmentos, timestamps e scores. Os tempos abaixo medem a parede da função WhisperX, incluindo preparo de áudio e inferência, sem incluir espera HTTP ou importação inicial do Python.

| Cortes | Recarga por arquivo (s) | Cache existente (s) | Economia do cache |
|---:|---:|---:|---:|
| 10 | 49,92 | 36,47 | 13,45 s · 26,9% |
| 30 | 119,01 | 66,85 | 52,16 s · 43,8% |

### Lotes com disputa real pela GPU

| Cortes | Iguais aos dois controles | Hits ASR/alinhador | Preempções por render | Parede do lote (s) | Soma de trabalho ativo (s) | Espera p95 do renderer (s) |
|---:|---:|---:|---:|---:|---:|---:|
| 10 | 10/10 | 7/7 | 2 | 139,32 | 101,53 | 2,36 |
| 30 | 30/30 | 26/26 | 3 | 184,89 | 129,07 | 2,41 |

A parede inclui espera pelos renders e novas partidas do processo CUDA. Por isso, as durações de lote sob disputa são maiores que os tempos dos controles internos em uma GPU sem fila. O maior tempo restante de arquivo ativo observado após o pedido de preempção foi **0,492 s**, e o maior tempo de descarga mais confirmação foi **1,803 s**. Nos cinco casos, o subprocesso saiu antes da troca de lease, nenhum novo corte foi iniciado entre o pedido e o despacho do render e a VRAM livre aumentou **4.191–4.462 MiB** no momento da entrega. Os arquivos pendentes retomaram em ordem, após o serviço concorrente. Esses percentis usam cinco preempções reais e indicam o máximo observado nesta amostra.

| Cortes | Pico VRAM global durante WhisperX | Incremento conservador sobre a base após saída | Pico RAM cgroup do satélite |
|---:|---:|---:|---:|
| 10 | 6.452 MiB | 4.137 MiB | 2.099 MiB |
| 30 | 7.441 MiB | 5.059 MiB | 2.405 MiB |

A reserva final de WhisperX foi fixada em **6.000 MiB VRAM e 6.000 MiB RAM**, considerando também os picos do Plano 013 com cortes mais longos (5.549 MiB incrementais de VRAM e 5.284 MiB de RAM). O orçamento do host permanece em 9.500/13.500 MiB. Cancelamento individual em execução e erro de mídia encerraram a janela e preservaram o próximo corte. Com timeout forçado de 0,75 s, o satélite confirmou saída com código `-15` em 3,26 s de descarga e o próximo corte chegou a resultado idêntico ao controle.

Exemplo reduzido de `result.performance` de transcrição fria. O campo `resource_window` também carrega a espera de recurso, a duração da janela e a confirmação da descarga anterior quando ela existe.

```json
{
  "cold_start": true,
  "audio_prep_sec": 0.339,
  "asr": {"cache_hit": false, "load_sec": 3.632, "infer_sec": 16.420},
  "align": {"status": "ok", "cache_hit": false, "load_sec": 1.766, "infer_sec": 1.070},
  "artifact_write_sec": 0.00132,
  "fallback_reason": null
}
```

## Comutação e reversão

O runtime da engine `1.2.0` foi implantado a partir de `28da424e52e1c111bafb94dbfbb2de4d857c0677`, com cliente mínimo `1.0.0`. O wrapper `0.2.0` foi exportado com seis arquivos verificados por SHA-256 e passou a exigir sessão interna autenticada. O cliente `1.1.1` existente continuou compatível. A comutação usou `--no-deps` nos dois serviços e reaproveitou as imagens. O `hf-renderer` manteve PID 15912, início às 13:34:48 BRT de 11/12/2026. `hf-studio`, `rea-video`, `bgremover` e downloader conservaram IDs e horários de início.

O backup de estado e da configuração está em `C:\Users\Havenox\backups\media8\plano-013a-20261211-235207`. O dump lógico SQLite conferiu antes e depois da comutação, com 628 jobs e `PRAGMA quick_check = ok`. As tags de retorno são `m8-media8-engine:rollback-pre-plano013a` e `m8-whisperx:rollback-pre-plano013a`. Como os serviços montam o código do host, a volta exige também recuperar o código anterior, rodar com as imagens preservadas e restaurar os envs do backup. Código anterior da engine em `6684e0444bcf033a7b196891967518ecf139d0cc`. O snapshot SQLite é proteção de contingência. Os testes de produção usam um SQLite temporário.

A suíte isolada da engine passou 116 testes e a suíte do protocolo WhisperX passou 2. Em produção, dois testes antigos de série herdaram `REA_SERIES_STAGED=true` enquanto seus mocks exercitavam o modo por episódio. O commit `32aa56e` fixou esse parâmetro só nos dois fixtures. A suíte relevante passou 7 testes com o ambiente `REA_SERIES_STAGED=true`, incluindo a cobertura dedicada ao modo por estágio. A rodada final no container de produção, com SQLite e storage temporários, passou **116/116**. O `m8.py check` do cliente `1.1.1` retornou **6/6**.

## Auditoria de integridade e purga

| Verificação | Antes | Depois |
|---|---|---|
| Projetos no SSD | 158 pastas, 11.184 entradas | 158 pastas e inventário idêntico, zero projetos de teste |
| Biblioteca SSD | 4.717 entradas `ref-profile` e 35 `Brand-Kit` | Mesmos inventários por caminho, tamanho e mtime |
| SQLite | 628 jobs, `quick_check = ok` | 628 jobs, mesmos IDs e dump lógico, `quick_check = ok` |
| RustFS | WARM 1.679 objetos em 24 prefixos, COLD vazio | Mesmas chaves, tamanhos e ETags, zero objetos de teste |
| Infraestrutura | 10 containers ativos e renderer PID 15912 | 10 containers ativos, somente engine e WhisperX recriados. Oito containers fora da comutação e renderer com IDs/horários preservados |
| Recursos de teste | 0 | 0 diretórios, projetos, containers, redes, volumes, imagens ou portas temporárias |
| Espaço livre C: / D: / G: | 105.364.996.096 / 378.957.058.048 / 28.335.267.840 bytes | 103.410.798.592 / 378.957.058.048 / 28.334.903.296 bytes |

O diretório temporário continha cerca de 6,13 GB em 5.257 arquivos antes da exclusão. O espaço livre global do C: subiu cerca de 6,14 GB após a purga. Os backups e as tags de rollback ficam disponíveis para operação. Auditoria de links da documentação canônica e dos quatro registros operacionais atualizados, 262 links locais conferidos e zero quebrados.

## Prontidão do Plano 013B

Priorizar o A2 para validar checkpoints diretos. A prévia voltou a levar 115,10 s em parede nesse cenário, com 104,35 s de stream do renderer e 3,44 s de transferência. Usar tempo por checkpoint e comparação visual no mesmo hash. Manter também o A3 para validar o estado temporal de WebGL. Os tempos da captura e do encode se sobrepõem e os eventos de composição do produtor vêm do primeiro chunk. Para testar workers e cache na etapa posterior, cruzar os eventos com os tempos dos demais chunks e medir a parede de ponta a ponta.
