# Plano 010 · Cancelamento de jobs e ref-profile por série

## Incidente e decisão

O lote de Amanak tinha 9 episódios e o de Ether2050 tinha 58. O cliente enviou 67 análises individuais. Cada resultado dessa rota pode publicar um perfil individual. O identificador de lote agrupava o acompanhamento, mas a fila gravava `running` antes de o scheduler conceder o lease. Por isso a API recusava o cancelamento de jobs ainda à espera de GPU. O scheduler também permitia dois leases do REA enquanto o satélite executava um job por vez.

O fluxo de série usa um manifesto ordenado e um job pai. Cada análise fica disponível como evidência reutilizável. A engine publica uma revisão consolidada com `scope: series` e conserva os perfis individuais com `scope: single`.

## Estado e cancelamento

O SQLite acompanha `queued → waiting_resource → running → cancelling → cancelled`. Uma execução também pode terminar em `completed` ou `failed`. A engine acumula os períodos de espera e execução em `wait_duration_sec` e `run_duration_sec`. Os campos anteriores `wait_sec` e `run_sec` continuam disponíveis. Os jobs expõem a data e o motivo do cancelamento, o ID remoto quando houver e o progresso de cobertura.

Quando o usuário cancela um job em espera, o scheduler elimina o waiter e reavalia as admissões. Um lote cancelado conserva o registro da solicitação no SQLite e devolve HTTP 409 em novas submissões com o mesmo ID. Para retomar, use um novo ID de lote. Cancelar de novo retorna o estado atual. Em execução, a engine solicita interrupção e mantém a reserva até um ponto seguro da operação. Nos satélites sem protocolo remoto de cancelamento, a chamada em curso termina antes de soltar o lease e o job deixa de avançar para outra etapa.

## REA remoto

O REA admite um lease por vez. A engine envia `wait=false` e uma chave idempotente, grava o ID remoto e consulta o satélite. Falhas de rede provocam nova consulta com a mesma identidade. O satélite consulta pontos de cancelamento entre as fases e encerra o grupo de processos dedicado. Se um filho resistir, aplica SIGKILL após SIGTERM. Publica `cancelled` depois de interromper a execução e limpar os arquivos daquela tentativa.

O lease permanece reservado durante a confirmação remota. Se a confirmação não chegar no prazo de alerta, o engine registra a pendência e continua consultando. Ao reiniciar, a engine reconcilia os jobs locais abandonados com `engine_restart_orphaned` e resolve as submissões REA interrompidas antes de reabrir a admissão. Uma solicitação anterior à publicação atômica impede a publicação. Uma revisão já publicada permanece consultável.

## Série, retomada e evidência

`POST /v1/ref-profiles/series` e `m8_rea_analyze_series` aceitam `series_id`, nome, episódios e cobertura. Cada episódio usa `project_id` com `rel_path`, `server_path` dentro do armazenamento da engine, URL, ou SHA-256 de evidência já existente. Pode incluir `transcript` ou `transcript_rel_path`. O primeiro retorno contém `series_job_id`, `batch_id`, `profile_id` e cobertura inicial.

A engine procura uma evidência pela identidade de bytes, pelas revisões do analisador e dos modelos e pelas opções compatíveis. Confere os hashes do breakdown e dos artefatos antes de reaproveitá-los. O catálogo público continua servindo os perfis individuais antigos, que também podem fornecer evidência para uma série. As análises novas feitas para uma série ficam em `library/ref-profiles/.episode-evidence`. Alterar a lista de episódios mantém o identificador do perfil e gera nova revisão quando a cobertura ou as evidências mudam.

O consolidado inclui distribuição por episódio, contagem de eventos e frequência entre episódios. Cada detecção cita episódio, timestamp, método, confiança disponível e ponteiro para o breakdown original. Os breakdowns e as transcrições continuam consultáveis por episódio. Registre `rea_coverage: N/M` em conclusões e indique separadamente as fontes de transcrição e quadros. Cobertura planejada por amostra usa `coverage_status: sample`. Falhas de análise exigem autorização explícita para publicar `partial`.

```text
python m8.py rea-series --series-id exemplo --manifest episodios.json --all
python m8.py rea-series --series-id exemplo --manifest episodios.json --sample 8
python m8.py batch-wait <batch_id>
python m8.py cancel <job_id>
python m8.py cancel-batch <batch_id>
python m8.py rea-series --series-id exemplo --resume
python m8.py rea-series --series-id exemplo --resume --publish-partial
```

Para séries com mais de oito episódios, a skill do cliente orienta confirmar amostra estratificada de 6 a 10 episódios ou cobertura completa. A última forma do comando publica a partir das evidências já disponíveis, mantendo visível a cobertura real.

## Operação e verificação

- Antes da manutenção, conferir `/v1/jobs`, `/v1/scheduler` e os contadores do `/health` da porta 9847. Renders com QA pendente contam como ativos. Preservar o HyperFrames, a biblioteca e os projetos.
- As tags `rollback-pre-plano010` apontam para as imagens existentes da engine e do REA. No REA, o rollback requer também os arquivos montados no container. O wrapper está em um checkout de desenvolvimento local e a implantação anterior não tinha revisão Git.
- A validação de série usa dois manifestos de 9 e 58 episódios simulados. Confere dois IDs públicos, reuso integral na repetição e uma chamada ao REA ao acrescentar o 68º episódio. O teste de cancelamento perde a primeira resposta da submissão e a primeira resposta de cancelamento. Em Linux, o teste do satélite verifica também um filho que ignora SIGTERM.
- Em 11/12/2026, dois renders de `b_fix9` mantiveram a trava fechada enquanto aguardavam QA. A manutenção começou às 03h58, depois que os dois jobs concluíram. Ether2050 terminou com 13 análises concluídas, 44 esperas expiradas pelo timeout do scheduler e 1 análise em execução cancelada na janela. Amanak terminou com 9 análises concluídas. O mecanismo de reaproveitamento validou as 22 evidências existentes. A limpeza moveu 46 temporários para a quarentena do backup. Os 35 arquivos de Brand-Kit e anexos mantiveram seus SHA-256.
- A produção recebeu a engine `7145a15` e o wrapper REA `1c80631`. Engine e REA foram recriados com seus mounts de código e imagens existentes. As tags de rollback `rollback-pre-plano010` correspondem a `f6b87df83dbf` (engine) e `112b304bb1b1` (REA). O cliente publicado está em `95ee960`.
- O container da engine passou os 102 testes. O cliente passou 15 testes e o REA passou quatro testes em Docker isolado. O teste real cancelou durante a etapa `stem_separation`. O subprocesso terminou, a VRAM foi de 785 MiB antes do ensaio para 950 MiB na amostra durante a execução e voltou a 789 MiB. O scheduler encerrou com `busy=false` e `waiting=0`. A checagem final confirmou seis satélites, HTTP 200 em 8780, 8785, 8790, 9847 e 3010, e zero projetos efêmeros ou staging ativos.

[Arquitetura](../architecture.md) · [API e MCP](../api-and-mcp.md)
