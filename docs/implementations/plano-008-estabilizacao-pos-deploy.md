# Plano 008 · Estabilização pós-deploy

## Renderer Windows e responsividade

Durante um render em quatro chunks foram observadas 32 execuções de `tasklist.exe` em aproximadamente 13 segundos, disparadas pelo sampler de memória do Chromium. Os processos carregavam componentes WMI. A coleta atribui a origem das chamadas ao renderer. A contribuição para a latência do desktop e o efeito na duração de renders longos não foram isolados com benchmark controlado depois da mudança.

O launcher da tarefa `HyperFrames-Renderer-Native` lê o `.env` e agora inicia o Node diretamente, com janela oculta e saída em append nos dois logs. Aplica `BelowNormal` ao processo Node, aguarda sua saída e devolve seu código. O Node principal herda `HF_CHROME_MEMORY_SAMPLER=false` do launcher. Os chunks são iniciados por `spawn` com o ambiente herdado e carregam o mesmo producer. A opção desabilita a telemetria de memória, preservando o controle do scheduler e os parâmetros de captura.

O processo que atende `:9847` confirmou `BelowNormal` e a flag `false` em seu próprio ambiente. Os limites ativos são 4 chunks globais, 2 renders e 1 worker interno. O Studio ficou na porta `:3010`. As verificações exigiram zero renders, chunks, leases, fila e jobs ativos antes dos reinícios autorizados.

## Reserva de VRAM

O projeto completo em 1080 × 1920 com WebGL, NVENC e quatro workers chegou a 4.578 MiB de VRAM global, com aumento de 2.764 MiB sobre a linha de base. A RTX 5070 tem 12.227 MiB físicos e o desktop mantém alocações mesmo em repouso. [Benchmark completo](../benchmarks/plano-008/webgl-1080p-windows-full-project.json)

| Campo | Produção |
| --- | ---: |
| Orçamento total de admissão `SCHEDULER_VRAM_BUDGET_MB` | 9.500 MB |
| Base `hf-renderer` para `dom-2d` e `webgl-light` | 2.000 MB |
| Acréscimo `SCHEDULER_WEBGL_EXTRA_VRAM_MB` | 1.500 MB |
| Reserva de `webgl-heavy` | 3.500 MB |
| Reserva extra de RAM `SCHEDULER_WEBGL_EXTRA_RAM_MB` | 2.048 MB |
| Timeout `SCHEDULER_WEBGL_TIMEOUT_SEC` | 3.600 s |

O perfil pesado continua exclusivo no pool de render. A RAM do processo Windows fica no host e fora do limite de memória do WSL2. O default geral de orçamento permanece 10.500 MB. A produção configura 9.500 MB para reservar espaço ao desktop. A revisão `360f843` foi publicada e implantada com a imagem anterior preservada em `m8-media8-engine:rollback-52686fc`. O build foi concluído antes da última checagem de ociosidade e da recriação exclusiva da engine.

## Manuais e versões do Starter Pack

O cliente `a9ade0b` recebeu o fluxo de decisão entre ref-profile, edit-preset e Brand-Kit, a descoberta de skills sob demanda, exemplos de módulos e o loop visual antes da entrega do Studio. A documentação de ritmo liga a intenção de compasso à primeira batida medida. O parser atual expõe batidas e palavras e requer a grafia `1_beats` para um intervalo inteiro de batida. [Playbook do cliente](../../../media8-engine-client/.agents/skills/editar-video-m8/SKILL.md)

O registro passou a expor oito versões `1.0.1` e as oito anteriores `1.0.0`. A API renderizou uma demo de cada publicação nova. Os hashes dos oito snapshots antigos foram aceitos como já instalados e os arquivos JS foram preservados byte a byte. O MCP conferiu os manuais e referências novas com o checkout. O compilador continua montando `apple-liquid-glass@1.0.0` ao receber o módulo integrado `liquid-glass-card@1.0.0`. [Seed do cliente](../../../media8-engine-client/skill-packages/library-seed.json)

## Validação operacional

- Engine com 93 testes aprovados no checkout e no container. A execução isolada no container fixou o default histórico de 10.500 MB apenas no ambiente do pytest por causa de uma asserção legada. O teste da API e a inspeção de produção verificaram 9.500 MB.
- Cliente com 7 testes aprovados. A CLI confirmou `check` saudável e 16 publicações em `skills-list`. O diretório de projetos ficou sem cópias de demos de instalação.
- Saúde conferida pelas APIs da engine, do renderer e do Studio. Seis satélites retornaram HTTP 200.
