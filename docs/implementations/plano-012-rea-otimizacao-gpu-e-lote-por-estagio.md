# Plano 012 · REA por estágio e otimização na RTX 5070

**Situação** · Validação isolada concluída. A liberação depende das travas de ociosidade e da verificação pós-deploy.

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

O [Plano 012](../plans/012-rea-paralelo-por-episodio-e-ffmpeg-gpu.md) registra os controles, as tolerâncias e os números por fase.

## Validação via API

A engine e o REA descartáveis concluíram três episódios reais em 447,55 s e publicaram um único ref-profile com cobertura 3/3. A fase serial de áudio ocupou cerca de 68 s. À marca de 69,49 s havia dois IDs de vídeo ativos na saúde do satélite. A evidência do primeiro episódio estava persistida aos 224,78 s enquanto o segundo e o terceiro ainda rodavam. A saúde ao término confirmou que os processos REA haviam saído. A vazão ponta a ponta foi 24,1 episódios/h, equivalente a cerca de 124–149 min para 50–60 episódios se a amostra for representativa.

A configuração inicial em ensaio usa 4.500 MiB de VRAM e 3.500 MiB de RAM para a janela de áudio, 5.500 MiB de VRAM e 6.500 MiB de RAM para a janela de vídeo e 2 workers. O limite de quatro episódios por onda limita o volume de arquivos intermediários. Os orçamentos do host continuam 9.500 MiB de VRAM e 13.500 MiB de RAM, com adicional de 1.500 MiB de VRAM no WebGL pesado.

No ensaio de Ether2050 com os episódios 04, 05 e 07, o pedido de render entrou aos 63,47 s, enquanto os dois primeiros vídeos ainda ocupavam a janela. O renderer adquiriu a GPU aos 284,88 s, após 221,41 s de espera, com o REA descarregado. O terceiro vídeo continuou sem ID remoto durante o render. A composição sintética de 60 quadros foi renderizada em 10,547 s de processamento, com Chromium em hardware, 1 worker e H.264 NVENC. A média de captura foi 87 ms.

O terceiro vídeo voltou a rodar após o render. Seu cancelamento, solicitado aos 300,38 s, chegou ao estado terminal em 2,57 s. Como a cobertura estava em 2/3, a engine preservou as duas evidências e aguardou a retomada para publicar. Na retomada, só houve um novo job remoto de vídeo. O worker reaproveitou o áudio que havia sido preparado. Após 216,19 s, a engine publicou um único perfil 3/3 e o satélite reportou zero jobs remotos. A composição, o MP4 de 6.927 bytes e os containers de teste foram removidos. O renderer e o Studio continuaram atendendo nas portas originais.

## Testes e versões

- Engine em container isolado com `pytest -v` · 108 aprovados.
- REA em container POSIX · 6 aprovados, incluindo cancelamento forçado do grupo de processos e rejeição de checkpoint corrompido.
- Cliente com `python -m unittest discover -s tests -v` · 21 aprovados.
- A engine 1.1.0 expõe as novas rotas por episódio e mantém 1.0.0 como versão mínima do cliente. O cliente 1.1.0 usa `job-episodes` e `cancel --episode`.

## Radar para o Plano 013

1. **WhisperX.** O primeiro teste documentado levou 130,96 s e o teste com pesos no disco levou 7,11 s. O primeiro tempo inclui download, então a diferença estabelece o custo daquele primeiro uso. Medir carga local, ASR, alinhamento por idioma e diarização separadamente dá a base para estimar o ganho de sessões quentes. Complexidade média, com maior retorno esperado em lotes homogêneos. [Operação do WhisperX](../../../../Havenox-PC/servicos/whisperx.md)
2. **Background Remover.** Já tem cache de modelos no subprocesso e pós-processamento CUDA. O ponto a medir é a diferença entre a primeira máscara, a propagação temporal e a codificação. A arquitetura por estágio só se justifica se essas fases tiverem restrições distintas e tempo suficiente para amortizar transferência e checkpoint. Complexidade média a alta pela consistência temporal do tracking. [Operação do Background Remover](../../../../Havenox-PC/servicos/background-remover.md)
3. **Render e Visual QA.** O renderer já usa chunks e filas, com os orçamentos calibrados por perfil. Medir a espera pelo QA e a duplicação de captura entre prévia e entrega é mais direto que introduzir modelos quentes no renderer. Complexidade baixa para observabilidade e alta se houver reaproveitamento de frames entre capturas com contratos diferentes. [Operação do HyperFrames](../../../../Havenox-PC/servicos/hyperframes.md)
