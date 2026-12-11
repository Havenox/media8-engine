# Plano 011 · SemVer, atualização do cliente e aprovação de entrega

## Motivo

Em um chat de investigação de legenda, o agente usou o fluxo automático de uma skill genérica, alterou uma composição e chamou o render final antes do aval do editor. A API recebia as pendências do modo `review` como alertas. O Plano 011 torna a aprovação parte do contrato do backend e alinha os manuais do cliente, da engine e da skill global.

## Aprovação na conversa

Um pedido de diagnóstico termina no relatório. Uma correção autorizada chega à receita, à compilação, ao Visual QA e ao link do Studio com a revisão e o `composition_hash`. O editor pode revisar no HyperFrames e aprovar no mesmo chat. O agente registra essa decisão em `POST /v1/projects/{project_id}/approve`, `m8_project_approve` ou `m8.py approve`, informando o hash que o editor viu e a nota do aval. Se o editor também aceitar alertas pendentes, registre `acknowledge_qa_warnings`.

Em `review`, o render de entrega retorna `409 approval_required` sem aprovação ou `409 approval_stale` quando a composição mudou. O MCP devolve o mesmo código de domínio com `status_code: 409` no resultado da ferramenta. O scheduler revalida o hash depois da concessão do recurso e antes de despachar ao renderer. Uma alteração na fila termina o job como falha, com o novo hash e o link do Studio no resultado estruturado. A captura Visual QA e a prévia continuam disponíveis.

`composition_hash` é o SHA-256 de um manifesto ordenado que inclui os arquivos renderizáveis de `hf/`, a receita e os manifestos ativos. Saídas, caches e arquivos temporários ficam fora. As capturas ficam vinculadas à revisão e ao hash que gerou a evidência.

Em `autopilot`, o pedido inicial deve autorizar a entrega direta. O agente registra `autopilot_authorized=true` e a `authorization_note`. A engine distingue falta de autorização e falta de evidência ou aprovação técnica atual. A credencial do renderer permanece no backend.

```text
python m8.py approve demo --hash HASH_REVISADO --note "Editor autorizou a entrega após revisão"
python m8.py render demo --quality delivery
python m8.py render demo --quality delivery --visual-qa-mode autopilot --autopilot-authorized --authorization-note "Editor pediu entrega direta"
```

## Versões e atualização

`GET /health` expõe `engine_version` e `min_client_version`. O cliente usa `version.json` com `version` e `min_server_version`. Publique o servidor primeiro e só publique o cliente quando a versão ativa satisfizer seu mínimo.

`python m8.py update` e `update.ps1` verificam a branch `main`, a árvore limpa e os requisitos de ambos os lados. A busca remota tem timeout. O fast-forward aponta para o commit inspecionado, mesmo se o remoto mudar logo após a checagem. A atualização executa a suíte do cliente, informa `tests_ok` e sinaliza `reload_skills` quando os manuais ou skills mudam.

Em `M8_AUTO_UPDATE=off`, `check` informa as versões e a compatibilidade. Em `notify`, padrão, o comando usa cache de cinco minutos e informa se existe atualização compatível. Em `on`, aplica também a atualização segura. Releia a skill quando `reload_skills` for verdadeiro.

[Arquitetura](../architecture.md) · [API e MCP](../api-and-mcp.md)
