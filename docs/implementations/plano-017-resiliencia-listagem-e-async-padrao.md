# Plano 017 · Resiliência de listagem e assíncrono transparente

O HTTP 500 de `GET /v1/projects` foi reproduzido em 103,8 s na engine 1.7.0. O `stat` implícito de `Path.is_file()` falhava com `EINVAL` no cache de transcode de um projeto HOT. Duas entradas devolviam Win32 1392 no host. O inventário tolerante em leitura levou 113,1 s, dos quais 112,2 s em varreduras locais de tamanho. A listagem S3 consumiu 0,41 s.

## Implementação

- O catálogo calcula tamanhos por projeto em um percurso, sinaliza entradas ilegíveis e mantém a estrutura de total e subtotais. O cálculo de `renders` inclui `hf/renders`. O caminho leve preserva metadados e omite tamanhos.
- A listagem S3 tem timeouts de conexão e leitura de 5 e 10 segundos, respectivamente, e até duas tentativas por chamada. Se a leitura remota falhar, o catálogo devolve os registros locais disponíveis e informa a degradação. Os contratos de integridade e política de cópia do armazenamento continuam em vigor.
- A fila guarda a chave por projeto, operação e `request_id` junto do SHA-256 do payload e do lote. Repetições equivalentes recuperam o ticket. Mudanças retornam conflito. A migração cria a tabela adicional sem expirar histórico na primeira inicialização.
- REST e as ferramentas MCP antigas mantêm seus defaults. As ferramentas pesadas oferecem submissão explícita. O render valida aprovação e identidade antes de admitir o pedido. O autopilot autorizado roda a captura pendente dentro do job e revalida a composição antes do render.
- A CLI 1.5.0 enfileira e acompanha operações pesadas, preservando a saída final. O operador pode destacar a espera com `--no-wait` ou acompanhar em lote com `--batch`. Ctrl+C encerra só a espera. Inspeção por URL e streaming mantêm seus contratos.

[Contrato REST e MCP](../api-and-mcp.md#catálogo-de-projetos-e-fila-genérica) · [Arquitetura](../architecture.md#catálogo-e-fila-de-admissão) · [Testes do catálogo](../../tests/test_plano017_listing.py) · [Testes da fila](../../tests/test_plano017_jobs.py)

## Validação e publicação

A engine é publicada e validada em produção antes de autorizar commit ou push do cliente. O corte usa o clone de produção com fast-forward e recria apenas `media8-engine`. As provas de produção, backup e integridade são registradas após o corte.
