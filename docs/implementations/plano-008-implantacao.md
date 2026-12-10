# Implantação do Plano 008

Registro técnico da validação e da comutação. Os nomes de pastas de backup são referências operacionais do host.

## Plano 008 · Janela de 2026-12-10

- Scheduler e fila sem operações ativas ou pendentes nas duas checagens anteriores ao build.
- Backup verificado por SHA-256 em `backups/plano-008-20261210-011125`, com 33 arquivos de Brand-Kit e 4 arquivos de estado.
- Fast-forward e push concluídos. `media8-engine` ficou em `52686fc` e `media8-engine-client` em `7e9b8a3` nas branches `main`.
- O clone de produção recebeu o pull e o `.env` foi preparado. O build foi interrompido antes da troca do container para preservar a disponibilidade exigida. O checkout rastreado, montado no container, voltou a `5834436` em HEAD destacado. O container anterior permaneceu ativo e `/health` respondeu `ok`.
- O `.env` em disco contém as variáveis preparadas para a próxima ativação. Os limites propostos de 2048 MB e 3600 s permanecem sem calibração. As revisões foram identificadas pelo REA-Video 0.1.0 e pelos SHA-256 dos pesos YuNet e UVR-MDX instalados.
- Os 33 Brand-Kits do backup foram novamente conferidos no destino, com zero arquivos alterados ou ausentes. Entre 86 diretórios HOT, as 29 composições com `hf/index.html` tinham GSAP local com o SHA-256 esperado. A consulta global aos projetos expirou e a janela terminou sem validar WARM/COLD.
- Pytest no novo container, seed, ensaios em RustFS e benchmark WebGL ficaram pendentes. A suíte real não iniciou e nenhum projeto efêmero desta janela foi criado.

### Auditoria complementar do RustFS · 2026-12-10

Consulta somente leitura confirmou 24 projetos WARM com composição HTML. Os 24 tinham GSAP local com o SHA-256 esperado. O bucket COLD não continha projetos. Nenhum prefixo de teste do Plano 008 foi encontrado nos buckets WARM ou COLD. O container anterior continuava ativo com o mesmo horário de início. A auditoria comprova a presença do asset, sem executar render dos projetos existentes.

A resolução editorial da engine em 52686fc foi executada sobre cópias temporárias das receitas e dos Brand-Kits. Passaram 29 de 29 composições HOT e 24 de 24 WARM. A checagem não usou GPU, não abriu projetos na versão nova em produção e não comprova render ponta a ponta.

## Plano 008 · Validação Blue/Green de 2026-12-10

- A engine candidata `52686fc` foi testada em `127.0.0.1:8781`, com SQLite, estado, biblioteca e projetos em uma árvore temporária. A porta `8780` permaneceu no container anterior e o health final respondeu `ok`. A porta `9847` atendia com renderer Windows nativo. Para a calibração WSL2, a imagem Linux HyperFrames 0.10.21 foi executada separadamente, em `127.0.0.1:9848`, com Chromium em software e sem repassar a GPU.
- Pytest no container candidato com 90 aprovados. Seed com oito skills instaladas e oito reaproveitadas. A proteção consultou a fila e o scheduler da produção e a saúde dos renderers antes de cada render.
- Dois leases `dom-2d` simultâneos e dois renders de Liquid Glass concluídos em 5,328 s e 5,390 s. A diferença média de 4,577 níveis RGB nas bordas superou o limiar de 0,5 com o módulo `liquid-glass-card@1.0.0`. O round-trip RustFS preservou o SHA-256 do GSAP e do runtime da skill. A composição restaurada renderizou novamente.
- Benchmark Three.js r186 com 320 × 180, 24 fps e 1 s. Chrome Headless Shell 158.0.8127.88. Render de aquecimento em 2,375 s. Três rodadas em 2,281 s, 2,328 s e 2,297 s. Picos WSL2 de 3054,0 MiB, 3050,3 MiB e 3051,3 MiB. Médias de captura de 66, 68 e 67 ms. O payload não informou o máximo. Admissão exclusiva observada e teto 2 restaurado.
- A fórmula do ensaio indicou 160 MiB extras e timeout de 4 s para essa cena de calibração. As referências de ativação continuam em 2048 MB e 3600 s para cargas de duração e resolução maiores. O renderer Windows não foi usado para medir esses limites.
- Limpeza verificada com zero projetos temporários no SSD e zero objetos com prefixo `_m8_plano008_` nos buckets WARM e COLD. Containers de ensaio, rede, imagem candidata e árvore temporária removidos. Resultados no [índice de benchmarks](../benchmarks/plano-008/README.md). Comutação da porta `8780` pendente de autorização.

## Plano 008 · Comutação final em 2026-12-10

- A engine da porta 8780 foi recriada com `media8-engine` em `52686fc`. O cliente ficou em `7e9b8a3`. Os dois repositórios já estavam em fast-forward nos remotos e os pushes não geraram alterações. A imagem anterior foi retida com a tag `m8-media8-engine:rollback-5834436`.
- O scheduler e a fila confirmaram zero operações ativas e pendentes antes da comutação. Backup em `backups/plano-008-cutover-20261210-034222`. Os 33 arquivos de Brand-Kit e os 4 de estado foram verificados por SHA-256. A cópia online do SQLite passou em `PRAGMA integrity_check`.
- `/health` respondeu `ok`. Os seis serviços em `/v1/satellites` responderam HTTP 200. `pytest -v` no container de produção passou com 90 testes e zero falhas, em diretórios temporários.
- O seed administrativo publicou as oito skills 1.0.0. A API `/v1/library/skills` e o MCP `m8_skills_list` retornaram oito itens. `m8_skills_read` leu o manifesto de `apple-liquid-glass@1.0.0`. As duas tools são de leitura. A instalação administrativa fica em `POST /v1/admin/skills/install` e a leitura por versão em `GET /v1/library/skills/{skill_id}/{version}`.
- O registro padrão foi confirmado em `GET /v1/admin/default-edit-preset`. `default_edit_preset_id=media8-preset-v1` aponta para o registro `edit-preset` 1.0.0 da biblioteca `/v1/library/edit-presets`. Os 33 arquivos de Brand-Kit mantiveram os hashes do backup.
- Novas famílias de rotas incluem `/v1/library/ref-profiles`, `/v1/library/edit-presets`, `/v1/admin/default-edit-preset`, `/v1/library/skills`, `/v1/admin/skills/install` e `/v1/projects/{project_id}/visual-qa/*`. O MCP passou a publicar 34 tools, incluindo `m8_ref_profiles_list`, `m8_ref_profile_read`, `m8_edit_presets_list`, `m8_edit_preset_read`, `m8_edit_preset_save`, `m8_skills_list`, `m8_skills_read`, `m8_visual_qa_artifacts` e `m8_visual_qa_verdict`.
- Limites ativos com `SCHEDULER_MAX_RENDER_HF=2`, `SCHEDULER_WEBGL_EXTRA_RAM_MB=2048`, `SCHEDULER_WEBGL_TIMEOUT_SEC=3600` e `VISUAL_QA_MAX_ROUNDS=2`. Hooks externos de QA visual vazios. Chave administrativa configurada. REA-Video 0.1.0 e pesos identificados por SHA-256.
- A validação Blue/Green confirmou refração do Liquid Glass, dois renders leves simultâneos, restauração RustFS e admissão exclusiva do WebGL. Na cena de 320 × 180 no WSL2, as três rodadas levaram de 2,281 a 2,328 s, com pico observado de 3054,0 MiB no WSL2 e pior média de captura de 68 ms. O renderer não publicou o máximo de captura. Naquele momento a calibração fina em 1080p ainda estava pendente. Relatórios em `docs/benchmarks/plano-008/`.
- Após a publicação, foram verificados zero projetos efêmeros HOT e zero objetos `_m8_plano008_*` nos buckets WARM e COLD.

### Calibração WebGL em 1080p · 2026-12-10

Cópia temporária de `k3d_explodida` do kit Three.js de `podcast-corte-1`, com saída de 1920 × 1080, 30 fps, 150 frames e 5 s. Renderer Linux HyperFrames 0.10.21 isolado em WSL2 com Chromium em software e libx264. O renderer Windows e a engine de produção continuaram ativos. Scheduler, fila e health do renderer ativo foram checados antes e durante o ensaio.

As três rodadas após o aquecimento duraram 141,641 s, 139,640 s e 137,469 s. As médias de captura foram 939, 926 e 911 ms por frame. O payload não informou o máximo. O WSL2 chegou a 2526,7 MiB de RAM total nas amostras e o pico de cgroup do renderer registrado pelo kernel foi 853,9 MiB. Para essa cena isolada, os valores recomendados são 1024 MB extras e 240 s. A produção manteve 2048 MB e 3600 s para a variedade de cargas e para o renderer Windows ativo, que ainda não havia sido medido nessa etapa.

A pasta da cópia e o container de ensaio foram removidos. O relatório permanece em `docs/benchmarks/plano-008/webgl-1080p-scene.json`.

### Comparação WebGL 1080p no renderer Windows · 2026-12-10

Cópia efêmera de `k3d_explodida` com 1920 × 1080, 30 fps e 5 s. As duas plataformas usaram `libx264` e um worker. O Windows usou Chromium em hardware e o WSL2 usou software. O Windows produziu as três rodadas em 17,188 s, 17,094 s e 16,985 s, com captura média de 82, 83 e 82 ms e seek médio de 3, 2 e 2 ms. O WSL2 levou 141,641 s, 139,640 s e 137,469 s, com captura média de 939, 926 e 911 ms e seek médio de 858, 828 e 801 ms. A média ponta a ponta foi 8,17 vezes menor no Windows.

No Windows, o pico amostrado foi 43,9 MiB de RSS no processo do renderer e 1293,5 MiB somando seus descendentes, incluindo o aquecimento. A RTX 5070 chegou a 2325 MiB de VRAM global e o maior aumento sobre a linha de base de uma rodada foi 422 MiB. O scheduler observou reserva de 2000 MB de VRAM e 2304 MB de RAM total, com admissão exclusiva. Recomendação mantida em 2000 MB de VRAM, 2048 MB extras de RAM e 3600 s de timeout. O teste de uma cena curta não justifica reduzir limites globais.

A cópia foi removida, a cena original manteve o SHA-256 e os endpoints 8780 e 9847 responderam health ok. O .env de produção permaneceu sem alterações. Relatório em `docs/benchmarks/plano-008/webgl-1080p-windows.json`.

## Projeto completo com WebGL e NVENC

Uma rodada em 1080 × 1920 a 30 fps admitiu um lease `webgl-heavy` e restaurou a capacidade de dois renders ao concluir. O limite de VRAM de 2000 MB ficou abaixo do delta medido. Consulte os [resultados e limites recomendados](../benchmarks/plano-008/README.md).
