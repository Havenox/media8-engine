# Plano 012 · REA por estágio e otimização na RTX 5070

**Situação** · Implantado em 11/12/2026, com validação isolada e verificação pós-deploy na RTX 5070.

## Arquitetura

Uma solicitação de série mantém um job pai. O SQLite registra status, estágio, IDs remotos de áudio e vídeo, IDs dos leases e localização da evidência de cada episódio. A fase de áudio usa uma sessão MDX-Net com lote 1. O processo é descarregado antes de iniciar a fase de vídeo. Dois workers de vídeo podem executar sob um único lease exclusivo de REA. O limite de workers do satélite deve acompanhar a configuração da engine.

Quando outro serviço registrado entra na fila, a engine para de despachar novos episódios na janela. Os trabalhos já iniciados terminam, o satélite encerra seus processos GPU e confirma a drenagem. Só então o scheduler libera o lease. O próximo episódio volta à fila do scheduler automaticamente. O cancelamento usa a confirmação terminal do job remoto e mantém a exclusividade até a drenagem.

O REA verifica SHA-256 da origem, revisão do modelo, lote, contagem, tamanho e hash dos arquivos de áudio. A engine verifica a revisão de evidência antes de solicitar ao satélite a remoção dos stems intermediários. As evidências podem terminar fora de ordem. O manifesto continua determinando a ordem do único ref-profile de série publicado. Publicação parcial continua dependendo de pedido explícito.

## Medições

| Medição | Controle | Variante |
|---|---:|---:|
| Pico MDX-Net no Ether2050 04 | 10.964 MiB, lote 4 | 3.943 MiB, lote 1 |
| Separação no mesmo ensaio | 56,51 s | 52,13 s |
| Fluxo de episódio frio no Ether2050 04 | 159,60 s | 157,37 s, lote 1 e JPEGs agrupados |
| Fluxo de episódio aquecido | 95,94 s | 98,34 s, lote 1 e JPEGs agrupados |
| Onda isolada de Ether2050 04 e 07 | 380,14 s, um worker de vídeo | 292,30 s, dois workers de vídeo |
| Vazão da onda isolada | 18,9 episódios/h | 24,6 episódios/h |
| Projeção linear a partir da onda isolada de dois episódios | 158–190 min para 50–60 | 122–146 min para 50–60 |

A onda de dois workers chegou a 5.436 MiB de RAM no cgroup e 2.451 MiB de VRAM global durante a fase de vídeo. A fase de áudio chegou a 3.492 MiB. O controle histórico de 17 episódios mediu 22,3 episódios/h de processamento, em outra amostra e sem contar a espera na fila. A projeção da tabela usa uma onda fria de dois episódios e ainda requer validação em escala.

No ensaio completo do Ether2050 04, o caminho agrupado preservou 34 planos, 119 cues e os hashes dos 68 JPEGs de início e fim de plano. Nos ensaios de decodificação, manter NVDEC com escala por CPU preservou cortes e quadros amostrados, mas aumentou o tempo em todos os casos. A escala CUDA perdeu um corte em Amanak 03. Os três estágios do RapidOCR reportaram CUDA. YuNet continuou em CPU na distribuição de OpenCV instalada.

O ensaio específico de artefatos comparou 362 JPEGs nos três episódios. Todos coincidiram byte a byte. A geração isolada caiu de 2,45 para 1,54 s no Ether2050 04, de 4,72 para 2,28 s em Amanak 03 e de 6,44 para 2,81 s no Ether2050 07. O FFmpeg passou de 362 invocações de extração para três passagens agrupadas, além da leitura de timestamps.

O [Plano 012](../plans/012-rea-paralelo-por-episodio-e-ffmpeg-gpu.md) registra os controles, as tolerâncias e os números por fase.

## Validação via API

A engine e o REA descartáveis concluíram três episódios reais em 447,55 s e publicaram um único ref-profile com cobertura 3/3. A fase serial de áudio ocupou cerca de 68 s. À marca de 69,49 s havia dois IDs de vídeo ativos na saúde do satélite. A evidência do primeiro episódio estava persistida aos 224,78 s enquanto o segundo e o terceiro ainda rodavam. A saúde ao término confirmou que os processos REA haviam saído. A vazão ponta a ponta foi 24,1 episódios/h, equivalente a cerca de 124–149 min para 50–60 episódios se a amostra for representativa.

A configuração inicial em ensaio usa 4.500 MiB de VRAM e 3.500 MiB de RAM para a janela de áudio, 5.500 MiB de VRAM e 6.500 MiB de RAM para a janela de vídeo e 2 workers. O limite de quatro episódios por onda limita o volume de arquivos intermediários. Os orçamentos do host continuam 9.500 MiB de VRAM e 13.500 MiB de RAM, com adicional de 1.500 MiB de VRAM no WebGL pesado.

No ensaio de Ether2050 com os episódios 04, 05 e 07, o pedido de render entrou aos 63,47 s, enquanto os dois primeiros vídeos ainda ocupavam a janela. O renderer adquiriu a GPU aos 284,88 s, após 221,41 s de espera, com o REA descarregado. O terceiro vídeo continuou sem ID remoto durante o render. A composição sintética de 60 quadros foi renderizada em 10,547 s de processamento, com Chromium em hardware, 1 worker e H.264 NVENC. A média de captura foi 87 ms.

O terceiro vídeo voltou a rodar após o render. Seu cancelamento, solicitado aos 300,38 s, chegou ao estado terminal em 2,57 s. Como a cobertura estava em 2/3, a engine preservou as duas evidências e aguardou a retomada para publicar. Na retomada, só houve um novo job remoto de vídeo. O worker reaproveitou o áudio que havia sido preparado. Após 216,19 s, a engine publicou um único perfil 3/3 e o satélite reportou zero jobs remotos. A composição, o MP4 de 6.927 bytes e os containers de teste foram removidos. O renderer e o Studio continuaram atendendo nas portas originais.

### Amanak completo

O ensaio usou as imagens da versão implantada em instâncias descartáveis e os mesmos nove arquivos do controle histórico, confirmados por SHA-256. Cada fonte foi montada em leitura. Os pares de vídeo se sobrepuseram e o episódio 04 teve sua evidência persistida antes do 03. O perfil final ficou em uma revisão 9/9 na ordem do manifesto. Cada breakdown devolvido pela API passou na verificação de SHA-256. O satélite terminou com zero jobs remotos.

| Medição nos mesmos nove arquivos | Controle histórico | Plano 012 |
|---|---:|---:|
| Tempo | 1.435,38 s de análise interna serial | 997,80 s ponta a ponta |
| Média por episódio | 159,49 s | 110,87 s |
| Vazão normalizada | 22,6 episódios/h | 32,5 episódios/h |
| Projeção a partir dos nove episódios | 133–159 min para 50–60 | 92–111 min para 50–60 |

A diferença entre o tempo de parede novo e a soma interna anterior foi de 30,5%. Os tempos incluem escopos diferentes. O controle histórico também acumulou espera por recurso, excluída da tabela. A projeção usa a vazão observada em uma série de nove episódios e pressupõe mídias e contenção semelhantes.

| Episódio | Fase de vídeo (s) | Pico RAM do cgroup (MiB) | Pico VRAM global (MiB) | Artefatos |
|---|---:|---:|---:|---:|
| 01 | 142,28 | 4.833 | 3.344 | 138 |
| 02 | 149,83 | 4.897 | 3.311 | 146 |
| 03 | 200,97 | 6.433 | 3.471 | 243 |
| 04 | 179,60 | 6.437 | 3.551 | 261 |
| 05 | 180,60 | 6.119 | 3.170 | 234 |
| 06 | 184,21 | 6.120 | 3.170 | 251 |
| 07 | 195,89 | 6.473 | 3.018 | 247 |
| 08 | 163,97 | 6.616 | 3.006 | 196 |
| 09 | 166,80 | 3.418 | 2.949 | 274 |

Foram verificados 1.990 artefatos além dos nove breakdowns. A utilização da GPU chegou a 74% na fase de vídeo. Os contadores de cgroup chegaram a 1.101 s de CPU acumulada e 391 MiB de escrita nas janelas medidas de um episódio. Esses contadores compartilham o cgroup entre workers e incluem trabalho sobreposto. O maior pico de RAM ficou 116 MiB acima da reserva inicial. A calibração operacional eleva a reserva de vídeo para 8.000 MiB, com cerca de 21% de margem. A janela mantém 5.500 MiB de VRAM, a reserva de áudio mantém 4.500/3.500 MiB de VRAM/RAM e o orçamento global mantém 9.500/13.500 MiB.

## Testes e versões

- Engine em container isolado com `pytest -v` · 108 aprovados.
- REA em container POSIX · 6 aprovados, incluindo cancelamento forçado do grupo de processos e rejeição de checkpoint corrompido.
- Cliente com `python -m unittest discover -s tests -v` · 21 aprovados.
- A engine 1.1.0 expõe as novas rotas por episódio e mantém 1.0.0 como versão mínima do cliente. O cliente 1.1.0 usa `job-episodes` e `cancel --episode`.
- Auditoria de documentação · 240 links locais em 21 documentos da engine e quatro fichas ou registros operacionais do host. Zero quebrados.

## Comutação de produção

| Entrega | Verificação |
|---|---|
| Engine `:8780` | 1.1.0, commit `8ec53b707c6bac6ffd2b6a02724b777f9da53736`, 108 testes no container com estado temporário |
| REA `:8785` | Wrapper 0.2.0, commit `507edbf2aa637d54f863cc66aca528309393f82d`, dois workers configurados, CUDA e NVENC disponíveis |
| Cliente | 1.1.0, commit `b78be2a83eecdbb12a41c9c6c19517345324bc0c` na main após validação da engine. O cliente instalado 1.0.0 passou no check sem autoatualização |
| Saúde | 6/6 satélites. Renderer com PID 15912 e Studio com o mesmo container e horário de início |
| Rollback | `m8-media8-engine:rollback-pre-plano012` e `m8-rea-video:rollback-pre-plano012` |
| Backup | `C:\Users\Havenox\backups\media8\plano-012-20261211-211149` |

As checagens de ociosidade registraram zero renders, chunks e jobs ativos e scheduler sem fila. Os fontes do REA foram exportados da revisão Git e verificados por SHA-256 no destino. A engine recebeu fast-forward a partir da main. O SQLite passou no `PRAGMA quick_check` antes e depois da migração e conservou os 628 IDs de jobs do backup. Os ensaios mantiveram as fontes reais e os pesos montados em leitura e os projetos, perfis e Brand-Kits existentes permaneceram no lugar.

## Radar para o Plano 013

1. **WhisperX.** O primeiro teste documentado levou 130,96 s e o teste com pesos no disco levou 7,11 s. O primeiro tempo inclui download, então a diferença estabelece o custo daquele primeiro uso. Medir carga local, ASR, alinhamento por idioma e diarização separadamente dá a base para estimar o ganho de sessões quentes. Complexidade média, com maior retorno esperado em lotes homogêneos. [Operação do WhisperX](../../../../Havenox-PC/servicos/whisperx.md)
2. **Background Remover.** Já tem cache de modelos no subprocesso e pós-processamento CUDA. O ponto a medir é a diferença entre a primeira máscara, a propagação temporal e a codificação. A arquitetura por estágio só se justifica se essas fases tiverem restrições distintas e tempo suficiente para amortizar transferência e checkpoint. Complexidade média a alta pela consistência temporal do tracking. [Operação do Background Remover](../../../../Havenox-PC/servicos/background-remover.md)
3. **Render e Visual QA.** O renderer já usa chunks e filas, com os orçamentos calibrados por perfil. Medir a espera pelo QA e a duplicação de captura entre prévia e entrega é mais direto que introduzir modelos quentes no renderer. Complexidade baixa para observabilidade e alta se houver reaproveitamento de frames entre capturas com contratos diferentes. [Operação do HyperFrames](../../../../Havenox-PC/servicos/hyperframes.md)
