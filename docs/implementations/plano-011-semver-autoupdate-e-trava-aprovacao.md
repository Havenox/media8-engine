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

## Aceite de produção

A engine `3759df4` foi implantada em 11/12/2026, às 05h17 no horário de São Paulo. A liberação confirmou zero jobs, renders e chunks ativos. O build usou a revisão publicada e instalou o pacote `media8-engine==1.0.0`. O `health` confirmou `engine_version=1.0.0` e `min_client_version=1.0.0`. Somente depois foi publicado o cliente `0a3edd2` com ambos os campos de versão em `1.0.0`. O comando de atualização contra o remoto devolveu `up_to_date`.

A suíte passou 106 testes no container da engine e 20 no cliente. Os testes cobriram mudança na fila, conflito por hash, bloqueios de autopilot e atualização com Git local. Em produção, um projeto efêmero confirmou `approval_required` em REST e MCP, `approval_stale` após edição de HTML, `autopilot_authorization_required` e `visual_qa_required`. O fixture foi removido e os seis satélites estavam disponíveis.

A tag `m8-media8-engine:rollback-pre-plano011` guarda a imagem anterior `f6b87df83dbf`. A cópia do código vinculado à imagem anterior e do SQLite ficou no backup `plano-011-20261211-051723`.

## Endurecimento v1.6.1 (auto-update resiliente e política de rede/sandbox)

Após incidentes em sessões do Codex rodando em sandbox sem rede (`network_access: false`) e bloqueios de auto-update por pastas locais não rastreadas (`projetos/`, `.production/`) somados a timeout curto (`4s`) de `git fetch`, o cliente `1.6.1` foi endurecido:

- **Auto-update ativo por padrão (`M8_AUTO_UPDATE=on`):** `cmd_check` e `.env.example` usam `on` por padrão.
- **Convivência com arquivos locais de trabalho:** `.gitignore` passa a ignorar `projetos/`, `.production/`, `prontos/`, `entregas/` e `tmp/`; `m8_update.py` verifica apenas arquivos rastreados alterados (`--untracked-files=no`) e colisões diretas entre arquivos não rastreados e os caminhos modificados pelo commit alvo.
- **Timeout resiliente e fallback local:** `git fetch` usa `15s` no `check` e `30s` no `update` (configurável via `M8_UPDATE_TIMEOUT`). Em falha transitória do fetch remoto, se `origin/main` já baixado localmente for um avanço fast-forward válido, o atualizador conclui a atualização e registra `fetch_warning`.
- **Diagnóstico e política obrigatória de rede/sandbox:** `check` e `update` emitem `health_error` e `network_hint` quando `/health` falha, e tanto `AGENTS.md` quanto `.agents/skills/editar-video-m8/SKILL.md` passam a exigir execução fora de sandbox sem rede antes de qualquer conclusão de indisponibilidade.
