# Plano 017 · Resiliência de listagem e assíncrono transparente

O HTTP 500 de `GET /v1/projects` foi reproduzido em 103,8 s na engine 1.7.0. O `stat` implícito de `Path.is_file()` falhava com `EINVAL` no cache de transcode de um projeto HOT. Duas entradas devolviam Win32 1392 no host. O inventário tolerante em leitura levou 113,1 s, dos quais 112,2 s em varreduras locais de tamanho. A listagem S3 consumiu 0,41 s.

## Implementação

- O catálogo calcula tamanhos por projeto em um percurso, sinaliza entradas ilegíveis e mantém a estrutura de total e subtotais. O cálculo de `renders` inclui `hf/renders`. O caminho leve preserva metadados e omite tamanhos.
- A listagem S3 tem timeouts de conexão e leitura de 5 e 10 segundos, respectivamente, e até duas tentativas por chamada. Se a leitura remota falhar, o catálogo devolve os registros locais disponíveis e informa a degradação. Os contratos de integridade e política de cópia do armazenamento continuam em vigor.
- A fila guarda a chave por projeto, operação e `request_id` junto do SHA-256 do payload e do lote. Repetições equivalentes recuperam o ticket. Mudanças retornam conflito. A migração cria a tabela adicional sem expirar histórico na primeira inicialização.
- REST e as ferramentas MCP antigas mantêm seus defaults. As ferramentas pesadas oferecem submissão explícita. O render valida aprovação e identidade antes de admitir o pedido. O autopilot autorizado roda a captura pendente dentro do job e revalida a composição antes do render.
- A CLI 1.5.0 enfileira e acompanha operações pesadas, preservando a saída final. O operador pode destacar a espera com `--no-wait` ou acompanhar em lote com `--batch`. Ctrl+C encerra só a espera. Inspeção por URL e streaming mantêm seus contratos.

[Contrato REST e MCP](../api-and-mcp.md#catálogo-de-projetos-e-fila-genérica) · [Arquitetura](../architecture.md#catálogo-e-fila-de-admissão) · [Testes do catálogo](../../tests/test_plano017_listing.py) · [Testes da fila](../../tests/test_plano017_jobs.py)

## Implantação e integridade

A engine 1.8.0 entrou em `:8780` em 12/12/2026 às 23h00 BRT, no commit `f75e5f5`. O fast-forward e o Compose recriaram somente `media8-engine`. O health confirmou cliente mínimo 1.0.0, Portaria ativa, Google Drive configurado e 6/6 satélites. O MCP publicou 42 ferramentas. A engine passou 209 testes antes da publicação e novamente no container publicado com estado e storage temporários. Depois desses gates, o cliente 1.5.0 foi publicado em `ccdde53`, exige engine 1.8.0 e passou 41 testes e 23 subtestes.

| Probe | Antes | Depois |
| --- | --- | --- |
| Catálogo completo com tamanhos | HTTP 500 em 103,8 s. O inventário tolerante em processo separado levou 113,1 s. | HTTP 200 em 12,711 s, com 186 projetos. |
| `?include_sizes=false` | O parâmetro ainda não existia. | HTTP 200 em 0,705 s, com 186 projetos. |
| `?tier=hot&include_sizes=false` | O parâmetro ainda não existia. O probe local sem tamanhos levou 0,17 s. | HTTP 200 em 0,247 s, com 162 projetos. |
| Cache ilegível em `sdc-npor-flash-logo-03` | Duas entradas com `EINVAL`. | As mesmas duas entradas, `sizes_partial=true`, `unreadable_entries=2`. |

| Superfície | Antes | Depois |
| --- | --- | --- |
| HOT | 162 projetos e 11.253 entradas | Mesma assinatura de metadados, inclusive as duas falhas de leitura. |
| Bibliotecas | 5.167 entradas | Mesma assinatura de metadados. |
| SQLite | 634 jobs, zero ativos e `quick_check=ok` | Os mesmos jobs e dump legado. Migração aditiva criou `engine_job_requests`. |
| RustFS | 1.679 objetos WARM, zero COLD | Mesmas contagens e assinaturas dos objetos. |
| Containers e renderer | 10 containers e renderer PID 79548 | Apenas a engine mudou, de `204a619c0ad2` para `fce4c0bed030`. Os demais mantiveram identidade e início. |
| Espaço livre C: | 93414215680 B | 93146386432 B |
| Espaço livre D: | 374310842368 B | 374310842368 B |
| Espaço livre G: | 28268298240 B | 28268298240 B |

## Backup e reversão

O backup verificado em `C:\Users\Havenox\backups\media8\plano-017-20261212-225941` contém a configuração local, 15 arquivos de estado, uma cópia consistente do SQLite e os inventários pré e pós-deploy. O dump lógico legado foi comparado após o corte e permaneceu idêntico. A tag `m8-media8-engine:rollback-pre-plano017` aponta para `sha256:52b562a3636dbb680dd64abb94a5cebb467fa5bf44b16a19e4338c326bdec296`. A revisão anterior do clone de produção é `53df8b498577cef63c71d2906780dfbc69532f18`.

Para reverter, confirme ociosidade, selecione a revisão anterior no clone e a imagem da tag de rollback. Recrie somente a engine e confira health, satélites e SQLite. Restaure o backup de estado apenas se uma divergência exigir recuperação. Os containers de ensaio usaram descarte automático e os testes no container publicado usaram caminhos temporários com remoção verificada.

O auto-update de 1.4.1 para 1.5.0 em clone descartável confirmou `reload_required=true`, `cli_changed=true` e `tests_ok=true`. A lista de releitura incluiu `AGENTS.md` e `.agents/skills/editar-video-m8/SKILL.md`. O checkout de uso permaneceu limpo na versão 1.4.0, revisão `9f68e90`.

A auditoria verificou 487 links locais e oito âncoras em 104 documentos da engine, do cliente e nos três registros operacionais atualizados do Havenox-PC. Não foram encontrados links quebrados. A purga final encontrou zero arquivos temporários do plano, containers de ensaio, volumes e redes descartáveis.
