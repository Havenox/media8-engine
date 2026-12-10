# Plano 008 — Perfis, skills e edição orientada por eventos no Media8

**Especificação fechada · 09/12/2026 · Pronta para iniciar a Fase 1**

O editor deve conseguir abrir um chat novo, selecionar um método de edição e aplicar a identidade de um cliente a material novo. O agente interpreta a intenção e as evidências. A engine valida as decisões estruturadas, agenda os serviços e produz uma composição reproduzível. A mesma receita deve explicar de onde veio cada escolha.

## 1. Arquitetura e responsabilidades

Existem exatamente três tipos de perfil, `ref-profile`, `edit-preset` e `Brand-Kit`.

| Componente | Responsabilidade | Leitura e escrita |
|---|---|---|
| `ref-profile` | Evidência descritiva de um vídeo, com variantes, revisões, índice e análise integral | O serviço publica revisões. O agente consulta em modo somente leitura durante o planejamento |
| `edit-preset` | Método reutilizável de edição, com parâmetros tipados, dependências e notas curtas | O editor seleciona um registro, cria por briefing ou deriva de um método e de uma ou mais referências |
| `Brand-Kit` | Identidade do cliente e preferências editoriais por categoria | O agente estrutura o briefing e documentos de marca. Promoções de feedback geram revisões explícitas |
| Skill Registry e provedor de runtime | Técnica, instruções para o agente e dependências locais do navegador | O administrador instala. O agente descobre e lê. O compilador monta os arquivos |
| `recipe/` | Instância de um projeto, com escolhas, versões, eventos, especificação, decisões por campo e relatórios | A engine fixa os insumos e publica cada revisão validada |

**Fluxo.** Briefing e evidências → planejamento pelo agente → seleção de um método e parâmetros do projeto → resolução pela engine → preparo dos assets → composição → revisão visual → Studio → render e QA de entrega. No modo `review`, aguardar aprovação no Studio. No `autopilot`, aplicar os mesmos controles e encaminhar pendências críticas para revisão.

**Invariantes.** Conservar `gpu-lock` e `ResourceScheduler` para a RTX 5070 de 12 GB, inclusive nas prévias. Preservar cenas `"locked": true` e dependências já usadas por elas. Validar caminhos confinados às raízes permitidas, duração e limites físicos das fontes, dimensões, capacidade de execução e consistência da timeline. Em transferências S3 conferir contagem, tamanho e SHA-256 no destino antes de remover a origem. Nenhum pedido editorial pode relaxar esses contratos.

## 2. Uma única resolução de configuração

**`edit-preset` (explícito ou padrão configurado) → `Brand-Kit` (respeitando escopo) → overrides explícitos do projeto.**

1. Resolver um único ID e revisão. Usar o registro indicado, criado ou derivado. Na ausência de escolha, consultar `default_edit_preset_id` na configuração persistida da biblioteca. O valor inicial é `media8-preset-v1`, registro comum de `edit-preset`, editável e substituível pelas mesmas operações dos demais. A origem da seleção serve à auditoria. Uma referência explícita inexistente gera erro identificável. Nunca carregar um segundo preset para preencher lacunas.
2. Validar a publicação autossuficiente antes de aplicar o kit. Resolver a categoria ativa pelo `category` obrigatório do método ou, se houver, pela substituição explícita de categoria do projeto. Fixar a categoria antes de consultar preferências. Formato de tela e categoria são independentes.
3. Copiar `engine_params`. Aplicar `identity_tokens` em `identity` e só o bloco `editorial_defaults[category]` correspondente à categoria ativa, respeitando as travas. Aplicar por último os overrides explícitos do projeto. Validar a configuração resultante antes de qualquer etapa dependente.
4. Gravar `recipe/resolved-config.json` com as versões, a seleção, a categoria e a origem de cada decisão. API, MCP, CLI, helpers, compilação e QA consomem a mesma revisão. Ao reabrir usar as versões fixadas. Atualização explícita recompõe e registra as diferenças.

| Situação | Decisão |
|---|---|
| `identity_tokens` | Fonte, paleta, logo, watermark e tom declarados pela marca sempre vencem o preset. Apenas o prompt explícito do projeto pode abrir exceção. Reservar `identity` aos tokens e aos overrides de marca |
| Mesma categoria | Cada valor explícito de `editorial_defaults` substitui a folha correspondente do método, mesmo preenchida, salvo proteção por `locked_params` |
| Outra categoria | Descartar o bloco inteiro, inclusive valores para campos ausentes no método. Sem correspondência, aplicar só a identidade |
| `locked_params` | Lista opcional de JSON Pointers RFC 6901 relativos a `engine_params`, por exemplo `["/caption/style","/camera/allow_return"]`. Validar caminhos existentes fora de `identity`. Proteger a folha ou toda a subárvore, inclusive contra troca do ancestral. Só um override explícito do prompt com `override_reason` pode mudar uma trava editorial. A trava de cena `locked` é independente |
| Campo omitido | Conservar a decisão anterior. Percorrer objetos por chave, tratar arrays como folhas atômicas e aceitar `0`, `false` e `[]` conforme o tipo. Rejeitar `null` salvo previsão expressa |
| Pedido só com `ref-profile` | O agente lê as evidências e materializa escolhas em `recipe/overrides.json` sobre o método selecionado por padrão ou cria um derivado. Estatísticas, OCR e observações do REA ficam fora do merge |

### Publicação autossuficiente

`category` é obrigatória em todo `edit-preset` (exemplos: `talking_head`, `promo_musical`, `podcast`, `institucional`). A publicação exige os quatro blocos estruturais completos. O esquema v1 usa como conjuntos obrigatórios de folhas os campos exemplificados nas seções 7.2 e 7.3 em `canvas`, `identity`, `camera` e `qa`. Validar dimensões e FPS positivos, tokens definidos, curvas e escalas válidas, durações e intervalos coerentes, zona segura contida na tela e limites de áudio e imagem. Rejeitar a publicação incompleta com o JSON Pointer do erro mesmo quando o kit poderia suprir o campo.

Para `split`, `broll`, `caption`, `grade`, `mask`, `audio` e `timing`, admitir omissão por desuso ou exatamente `{"enabled": false}`. Quando ativos, exigir `enabled: true` e os parâmetros consumidos pelo recurso. Uma ativação posterior exige um bloco completo. Ao desligar, remover as demais chaves do bloco e verificar travas nos descendentes. É proibido suprir decisões editoriais silenciosamente em `scene_builder`, `camera_captions`, `asset_curator`, `clients`, `portao`, templates, CLI ou MCP. Na autoria via API, CLI ou MCP pode-se copiar uma revisão existente, materializar e validar o novo registro completo. O pai serve para rastreabilidade e comparação, sem leitura complementar durante a compilação.

### Auditoria da resolução

`field_provenance` associa cada folha de `effective` a uma origem versionada e seu JSON Pointer. `discarded` registra, por ponteiro de destino, uma lista de candidatos rejeitados ou substituídos, com origem, valor e motivo. Expandir blocos de outra categoria em folhas para auditoria sem aplicá-los. Arrays contam como uma folha, inclusive vazios. A justificativa em `override_reason` pode cobrir um conjunto de mudanças identificadas na revisão. Evidências citadas e hashes de entrada ficam vinculados ao projeto. Preservar o registro pai e manter mudanças pontuais no projeto até promoção deliberada.

## 3. Biblioteca de referências e preservação do REA

Hoje os dois caminhos de `clients.py` chamam `POST /v1/decompose-json?wait=true` para arquivos no servidor ou `POST /v1/decompose?wait=true` para upload e tentam apagar o job no `finally`. O cliente imprime o retorno de `POST /v1/rea/analyze`. A ingestão por URL com `intent=rea_analyze` também limpa o arquivo temporário. A integração proposta deve atender aos dois caminhos.

1. Procurar por plataforma e ID estável antes do download. Preservar URL de origem, aliases e intervalo solicitado. Remover apenas parâmetros de rastreamento conhecidos. Para links mutáveis conferir revisão do provedor ou permitir atualização explícita. Para uploads calcular SHA-256 completo dos bytes analisados. Downloads em resoluções diferentes podem compartilhar publicação e manter hashes distintos. Vincular uma recodificação sem ID mediante confirmação. Manter a origem e a transformação quando houver normalização.
2. Identificar a revisão por variante, versão do REA e modelos, opções efetivas, correções e cobertura. Reusar se a revisão satisfizer o pedido. Uma análise sem OCR não atende a uma consulta de texto. Serializar solicitações concorrentes equivalentes com chave única, devolver a revisão publicada e permitir retomada idempotente.
3. Reter o job por pelo menos 30 minutos após a inferência e liberar o lease do `gpu-lock` assim que ela terminar. Fora do lock, baixar `GET /v1/jobs/{job_id}/breakdown` integralmente e todos os artefatos referenciados por `GET /v1/jobs/{job_id}/files/{rel_path}`, inclusive storyboards, frames, relatórios, overlays e faixas. Preservar o JSON original byte a byte. Resolver seus caminhos por manifesto local de arquivos com tamanho, SHA-256 e localização durável. Impedir traversal e referências que escapem do job.
4. Gravar em staging na biblioteca `D:\M8StudioData\library\ref-profiles\<id>\<revisão>\`, validar o manifesto completo e publicar atomicamente antes de `DELETE /v1/jobs/{job_id}`. Em falha de cópia manter o job recuperável, registrar pendência e tentar novamente dentro do TTL. Se o TTL vencer, registrar análise incompleta e exigir nova coleta. Falha de limpeza após publicação permite repetir só o DELETE. Arquivar ou remover um projeto conserva as revisões compartilhadas.
5. Disponibilizar catálogo, índice por assunto, plano e intervalo, trecho de evidência, artefatos e acesso ao JSON integral. Distinguir medição, inferência, confiança e correção humana. O agente pode citar uma decisão de Flash sem transformar motivos específicos daquela gravação em regras universais.

## 4. Skill Registry e provedor de runtime

Centralizar pacotes versionados na máquina do motor. Os clientes conectados descobrem capacidades pela rede. A skill Pulso 3D hoje está no clone local em `.agents/skills/pulso-3d/`. Seu material orienta a autoria do método e das técnicas reutilizáveis.

```text
D:\M8StudioData\library\skills\<skill-id>\<semver>\
├── manifest.json
├── SKILL.md
├── m8-bridge.md
├── references\
├── runtime\
└── examples\
```

### Instalação e segurança

`skills_install` recebe URL Git e ref exata ou pasta local de administração. Resolver tag para commit imutável, registrar origem e hash de conteúdo. Para pasta local fixar snapshot por SHA-256. Recusar branches flutuantes, colisão de ID/versão com bytes diferentes, paths absolutos, travessia e links externos à raiz. Reinstalar um pacote idêntico é idempotente.

Em staging, validar manifesto, semver, hashes, entradas, licenças declaradas, schema de parâmetros e dependências. Aceitar documentos declarativos, referências, um ou dois exemplos mínimos e assets de navegador em sandbox. Manter `host_scripts_policy: "disabled"`. Bloquear instalação automática de dependências e execução de Python, Node, scripts de shell ou hooks no host/container. Integrações de host exigem revisão e aprovação administrativas explícitas fora do fluxo automático. Tratar textos externos como dados sujeitos ao contrato local. Isolar o navegador de rede, credenciais e arquivos alheios ao projeto.

Exigir ou gerar `m8-bridge.md` e obter aprovação do administrador autenticado. Para cada render de `examples/` durante `skills_install`, submeter um job ao `ResourceScheduler` com o custo do manifesto e respeitar `gpu-lock`. Proibir chamadas diretas ao `hf-renderer` fora da fila. Publicar somente após validar um ou dois exemplos. Reter as versões referenciadas em receitas. Para atualizar, instalar uma nova versão e promover a referência deliberadamente.

### Contrato obrigatório de m8-bridge.md

- Toda animação em Three.js, Canvas, GSAP ou CSS deve ser função pura do frame ou tempo virtual fornecido pelo HyperFrames e das entradas fixadas. Proibir `Date.now()`, `performance.now()`, `THREE.Clock()` e deltas livres de `requestAnimationFrame`. Fixar sementes e garantir busca arbitrária de frame, inclusive retrocesso.
- Render 100% offline. JS, CSS, GLSL, fontes e demais dependências devem vir do runtime local verificado. Proibir CDN e chamadas de rede externas em captura. Usar viewport e aspecto do projeto, respeitar `locked` e `gpu-lock`.
- Declarar entradas, saídas, assets, módulos compatíveis, ordem das camadas e descarte de recursos WebGL. Verificar as regras por inspeção e render isolado. Um documento de instruções sozinho não garante conformidade.

### Descoberta progressiva e interfaces propostas

| Operação | REST e MCP | CLI e efeito |
|---|---|---|
| `skills_install` | `POST /v1/admin/skills/install`, acesso administrativo exclusivo | `m8.py skills-install --git URL --commit SHA` ou `--path PASTA`. Retorna versão, digest e validação |
| `skills_list` | `GET /v1/library/skills`, MCP `skills_list` | `m8.py skills-list`. Retornar apenas `id`, `version`, `summary`, `tags`, `render_profile` |
| `skills_read` | `GET /v1/library/skills/{id}/{version}`, MCP `skills_read` | `m8.py skills-read ID@VERSAO`. Entregar bridge e instrução quando selecionada. `?reference=...` ou `--reference` solicita um arquivo permitido |
| `skills_mount` | Interna ao `scene-builder` | Ler `skills_used`, verificar versões e hashes, copiar fisicamente `runtime_files` em `hf/assets/skills/<id>/<semver>/` e comunicar o custo ao scheduler |

O editor pode pedir “use media8-preset-v1 com threejs-scene-motion na abertura”. Resolver e fixar a skill no projeto, com entradas e escopo da cena. O registro selecionado permanece na mesma versão. Para uso permanente, salvar `skill_refs` pinadas com parâmetros, em nova revisão ou novo ID se for uma derivação. Manter `engine_params` estrito e `editorial_notes` breves. Carregar prosa apenas por `skills_read`. Rejeitar versões incompatíveis que disputem o mesmo runtime e identificar a dependência problemática.

**Portabilidade.** `skills_mount` materializa arquivos regulares independentes em `hf/assets/skills/<id>/<semver>/`, mantendo a estrutura relativa a `runtime/`. Proibir symlinks, junctions ou dependência da pasta de origem. Conferir SHA-256 de cada arquivo contra `runtime_files` após cópia em staging e antes de publicar. Verificar o mesmo manifesto após `HOT → WARM → HOT` no RustFS. Studio e renderer devem ler a cópia do projeto por seus bind mounts mesmo com a biblioteca inacessível.

### Starter Pack Curado de 8 Skills

O administrador executa `m8.py skills-seed --manifest library-seed.json` contra a biblioteca central `D:\M8StudioData\library\skills\`. Manter seed e pacotes fora do Git do `media8-engine`. O manifesto declarativo fixa ID, versão, origem, commit ou snapshot, subconjunto permitido, hashes e perfil de render. Processar cada item com as mesmas validações, autorização e fila de `skills_install`. Reexecução idempotente. Publicar no catálogo apenas versões aprovadas, com os cinco campos de `skills_list`. O manifesto ilustrativo da seção 7.5 representa uma instalação adicional, fora das oito entradas iniciais.

| ID no registry | Origem e escopo autorizado | `render_profile` | Uso |
|---|---|---|---|
| `animation-principles` | `iart-ai/motion-skills`, instrução agnóstica sem scripts | `dom-2d` | Easing, antecipação, follow-through e tempos de entrada e saída |
| `motion-art-direction` | `iart-ai/motion-skills`, instrução agnóstica | `dom-2d` | Hierarquia visual, ritmo de composição, contraste e consistência |
| `beat-sync-editing` | `iart-ai/motion-skills`, instrução agnóstica | `dom-2d` | Análise de cortes e ênfases em relação a batidas e onsets em `recipe/events.json` |
| `motion-broll` | `Barty-Bart/motion-graphics`, somente `motion-broll` | `dom-2d` | Inserções gráficas de B-roll ancoradas em palavras do WhisperX |
| `explainer-high-energy` | `Barty-Bart/motion-graphics`, somente `explainer-high-energy` | `dom-2d` | Cards, destaques e transições de explicativos e Reels |
| `animated-infographic` | `iart-ai/motion-skills`, recorte HTML e SVG sem Remotion ou Manim | `dom-2d` | Gráficos, contadores, barras e infográficos SVG/CSS/GSAP |
| `apple-liquid-glass` | Autoral Media8, com base na documentação oficial Apple Liquid Glass e em SVG/CSS do Chromium | `dom-2d` | Refração nas bordas, brilho de quina e contraste adaptativo, mantendo `render_hf=2` quando configurado |
| `threejs-scene-motion` | `cloudai-x/threejs-skills`, somente `fundamentals`, `geometry`, `materials`, `lighting` e `shaders` | `webgl-heavy` | Cenas e títulos 3D em Three.js r186. Bridge exige `WebGLRenderer`, assets locais offline e relógio virtual determinístico |

**Skill nativa `apple-liquid-glass@1.0.0`.** O arquivo `runtime/liquid-glass.js` deriva da distância assinada (SDF) do contorno um mapa de deslocamento para a refração óptica das bordas. Aplicar `backdrop-filter: url(#lg-refract)` e `<feDisplacementMap color-interpolation-filters="sRGB">` com identificadores isolados por instância. Ajustar brilho especular de quina e contraste conforme o fundo. Verificar suporte efetivo no Chromium do renderer por comparação com o filtro desligado. Se houver somente desfoque, reprovar o exemplo. Manter o perfil `dom-2d`.

### Exclusões curadas

| Origem avaliada | Decisão de governança |
|---|---|
| `OpenAEC-Foundation/Three.js-Claude-Skill-Package` (ex-`Impertio-Studio`) | Redundante com `cloudai-x/threejs-skills`, base r160+ frente a r186 e escopo BIM/IFC, física de jogos e React Three Fiber fora do recorte |
| `mattypark/Motion-graphics-skill` | Orquestra Playwright, Whisper, `rembg` e áudio por fora da engine, em conflito com o MCP Gateway e o `gpu-lock` |
| `Barty-Bart/motion-graphics` · `object-separation` e `sound-effects` | Redundantes e menos adequados que SAM 3 + MatAnyone 2 no `background-remover` e `vendor_helpers/assets/sfx/` com `plano_sfx.py` |
| `iart-ai/motion-skills` · Remotion, After Effects, Manim e `scripts/` | Runtimes fora do HyperFrames ou execução no host bloqueada por `host_scripts_policy: "disabled"` |
| `haider-nawaz/liquid-glass-skill` e `mockflow-apple-liquid-glass` | SwiftUI/iOS e MCP do MockFlow WireframePro, respectivamente, incompatíveis com o runtime HTML/CSS/SVG |
| `zhuyansen/awesome-claude-video-skills` | Diretório de consulta externa, excluído da instalação |
| `img2threejs/img2threejs` | Backlog futuro para gerar assets 3D sob demanda. Requer pipeline Python no host e fica fora do Plano 008 |

### Admissão de render

Usar o maior custo entre as skills da receita, incluindo as adicionadas pelo prompt: `dom-2d`, `webgl-light`, `webgl-heavy`. Registrar a classificação no projeto e transmiti-la à admissão do job HTTP/MCP, síncrono ou em lote. A ficha do HyperFrames registra Chromium em Docker/WSL2 com `browserGpuMode: "software"` e 16 GB de RAM no WSL2. O endereço configurável do renderer exige confirmar o backend ativo antes de dimensionar margens.

Com qualquer `webgl-heavy`, reduzir automaticamente **`render_hf=2 → 1`**. Ao chegar à vez do pesado, impedir novas admissões de render, aguardar a drenagem dos renders ativos, reservar RAM adicional e conceder exclusividade no pool atomicamente. Aplicar timeout ampliado à captura, ao stream HTTP e ao lease, distinguindo espera em fila de execução. Parametrizar margens por benchmark de pico de RAM e tempo no ambiente alvo. Se a reserva exceder o orçamento, devolver diagnóstico. Cancelamento, falha e conclusão liberam a reserva e restauram o teto configurado após encerrar o trabalho efetivo. Preservar teto 1 onde já configurado. Expor fila, custo, RAM e motivo do limite em `GET /v1/scheduler`.

## 5. Motion Modules e timeline

Evoluir `scene_builder.compile_project_scenes` para compor primitivas do HyperFrames versionadas, testadas e validadas antes da escrita. O agente escolhe módulos e props. O módulo controla layout, empilhamento, máscara e animação. Resolver aliases de versão maior para versão exata na receita. Cada instância tem ID único, cena, trilha, início, duração, área, camada e props com schema fechado. Usar coordenadas relativas ao viewport ou conversão explícita da tela-base. Isolar seletores CSS e IDs por instância.

| Módulo | Props mínimas e validação | Teste de componente |
|---|---|---|
| `split-3layer@v2` | `base`, `top`, `foreground` como IDs de assets, `height_ratio` entre 0 e 1 e `feather` como par ordenado normalizado | Conferir alinhamento da câmera, mídia superior e recorte em dois aspectos |
| `text-behind-subject@v1` | `text` não vazio, `mask_asset` com alfa, `font_token` existente, `depth_px` positivo | Conferir texto entre fundo e sujeito, legibilidade e contorno de mãos |
| `beat-zoom-pulse@v1` | `scale_from`, `scale_peak` e `scale_to` positivos, `origin` normalizada, `ease` conhecida | Verificar escala e origem em frames de fronteira e busca fora de ordem |
| `kinetic-headline@v1` | `tokens` como lista de palavras, `font_token`, `max_lines` inteiro positivo | Conferir quebras, área útil e entrada da primeira palavra |
| `liquid-glass-card@1.0.0` | `variant` enum `pill`, `card` ou `lower_third`, `title` e `subtitle` strings, `radius_px` e `refraction_strength` números não negativos, `tint_token` de cor existente, `safe_contrast: true` obrigatório | Renderizar sobre vídeo em movimento no `hf-renderer`, verificar deslocamento de borda, contraste e legibilidade em fundos claros e escuros. Rejeitar vidro sobre vidro |

**Vínculo do Starter Pack.** As oito skills da seção 4 orientam a escolha e a validação das primitivas. Fixar as técnicas usadas em `skills_used`. A skill `apple-liquid-glass@1.0.0` fornece o runtime de `liquid-glass-card@1.0.0` para lower-thirds, pílulas, cards de estatística e CTAs flutuantes. Proibir sobreposição de vidro sobre vidro, inclusive entre instâncias. Para cenas Three.js aplicar o bridge e o perfil pesado da seção 4.

Manter segundos absolutos para projetos existentes. O modelo de eventos aceita identificadores como `at: "word:Flash"`, `at: "beat:12"` e `duration: "2_beats"`. O catálogo de análise do material alvo inclui palavras alinhadas pelo WhisperX e medições de batidas, onsets, viradas e picos de energia pelo REA ou módulo de áudio. Guardar em `recipe/events.json` a fonte analisada, SHA-256, revisão do extrator, base temporal, índice, intervalo e confiança de cada observação. Confirmar cobertura do extrator antes de declarar eventos disponíveis. Tratar a análise de cada faixa de destino separadamente da referência.

Especificar ocorrência quando a palavra se repetir, usar índices iniciados em 1 e diagnosticar evento ausente, ambíguo ou fora da mídia. Registrar expressão, evento escolhido e frame resolvido. Converter a fronteira temporal para o frame mais próximo no FPS do projeto, com empate para cima e fim exclusivo. Verificar duração positiva, limites físicos e conflitos de camada. Mudança da fonte invalida o mapa correspondente. Comparar as medições musicais no domínio de análise e validar as primitivas visuais em composições silenciosas.

## 6. Visual QA Loop antes do Studio

Na Macro-Fase 1 a engine gera, persiste e oferece via API e MCP o PNG de prévia e a folha anotada. O próprio agente orquestrador com visão (Codex, Claude, Gemini ou equivalente) inspeciona as imagens e devolve um parecer estruturado. A engine é agnóstica ao provedor e reserva **0 MB adicionais de VRAM para VLM local na RTX 5070**. A captura e o SAM 3 usam seus próprios recursos agendados. Somente em `autopilot` totalmente headless sem agente com visão é permitido um hook configurável de VLM externo por API. Manter o `portao.py` na entrega.

1. **Antes do MatAnyone 2.** Para cada recorte novo chamar `POST /v1/mask/preview` do `bgremover` em `:8765` sob o scheduler. Inspecionar o PNG do SAM 3 com overlay vermelho, junto do frame original. Verificar pessoa, cabelo, mãos, microfone, suporte, instrumento e falsos positivos. Se necessário ajustar pontos, prompts ou frame âncora. Submeter ao processamento completo somente uma máscara aprovada. Reusar a mesma seleção e conferir o resultado em movimento no segundo checkpoint.
2. **Após compilar.** Capturar localmente os frames críticos da composição com o runtime fixado. Criar contact sheet com IDs e tempos na abertura, entrada de legenda, pico de split, oclusão 3D e encerramento. Verificar contra `edit-preset`, `Brand-Kit` e briefing. Procurar recorte amputado, pessoa flutuando, rosto cortado, texto ilegível, contraste insuficiente, camadas trocadas e B-roll fora de contexto. A folha de arquivos-fonte do asset-curator atende a outra etapa.
3. **Correção limitada.** Usar um orçamento global de uma ou duas rodadas automáticas por revisão do projeto, padrão duas, compartilhado entre checkpoints. A inspeção inicial não consome rodada. Agrupar ajustes, atualizar apenas cenas desbloqueadas, invalidar derivados afetados e repetir os checkpoints correspondentes. Encerrar ao aprovar, esgotar o orçamento ou repetir a mesma falha sem melhora. Proibir alteração automática dos perfis publicados e de dependências de cenas travadas.
4. **Parecer.** Propor `GET /v1/projects/{id}/visual-qa/artifacts` e `POST /v1/projects/{id}/visual-qa/verdict` com equivalentes MCP `visual_qa_artifacts` e `visual_qa_verdict`. Devolver imagens e IDs da revisão. Validar o parecer contra a revisão e o hash das imagens, rejeitar respostas obsoletas e persistir em `recipe/visual-qa.json` a origem, checkpoint, cena, frame, evidência, resultado, severidade, confiança, alteração e tentativa.
5. **Saída.** Em `review`, visão indisponível ou inconclusiva gera alerta no relatório e libera normalmente o link do Studio (`:3010`) com cenas destacadas para o humano. Se faltar máscara válida, sinalizar a cena e manter a última prévia válida ou indicar o recorte pendente. Em `autopilot`, parar antes do render final e encaminhar à revisão humana qualquer pendência crítica ou resultado inconclusivo de máscara ou legibilidade, inclusive por indisponibilidade de visão.

## 7. Contratos JSON propostos

Exemplos completos de instâncias para teste de contrato. IDs externos, hashes, commits, marcas e mídias são ilustrativos. `schema_version` identifica o contrato, `version` identifica uma publicação imutável. Validar objetos por lista fechada de chaves, tipos, unidades, enums e referências existentes. IDs de assets sempre são relativos à raiz autorizada. Rejeitar propriedades desconhecidas com caminho do erro. Versões publicadas e dependências ficam disponíveis para recompilação.

### 7.1 ref-profile · referência e evidência navegável

```json
{
  "schema_version": 1,
  "type": "ref-profile",
  "id": "ref-demo",
  "version": "1.0.0",
  "title": "Demo de palco",
  "publication": {
    "platform": "youtube",
    "stable_id": "DemoId00001",
    "original_url": "https://www.youtube.com/watch?v=DemoId00001",
    "aliases": ["https://youtu.be/DemoId00001"]
  },
  "variants": [
    {
      "id": "url-720",
      "source": "url",
      "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "width": 1280,
      "height": 720
    },
    {
      "id": "upload-1080",
      "source": "upload",
      "filename": "palco.mp4",
      "sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      "width": 1920,
      "height": 1080,
      "link_reason": "editor_confirmed"
    }
  ],
  "analyses": [
    {
      "revision": 1,
      "variant": "upload-1080",
      "created_at": "2026-12-09T12:00:00Z",
      "analyzer": "rea-video@0.1.0",
      "model_manifest": "r1/models.json",
      "options": {
        "lang": "en",
        "engine": "hyperframes",
        "ocr": true,
        "stems": true,
        "packaging": true,
        "use_vlm": false,
        "memory": false
      },
      "breakdown": "r1/breakdown.json",
      "breakdown_sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
      "artifact_manifest": "r1/files.json",
      "artifact_manifest_sha256": "dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd",
      "status": "ready"
    }
  ],
  "agent_index": [
    {
      "topic": "oclusao",
      "analysis_revision": 1,
      "shot": "shot_002",
      "start_s": 1.2,
      "end_s": 2.4,
      "kind": "observation",
      "confidence": 0.92,
      "note": "O ombro encobre parte do título.",
      "pointer": "/shots/1",
      "frame": "shots/shot_002.jpg"
    }
  ]
}
```

### 7.2 edit-preset · media8-preset-v1

```json
{
  "schema_version": 1,
  "type": "edit-preset",
  "id": "media8-preset-v1",
  "version": "1.0.0",
  "category": "talking_head",
  "locked_params": [],
  "engine_params": {
    "canvas": {
      "width": 1080,
      "height": 1920,
      "fps": 30
    },
    "camera": {
      "allow_return": false,
      "min_duration_s": 0.45,
      "duration_s": 0.58,
      "scale_from": 1,
      "scale_peak": 1.15,
      "ease": "power2.inOut",
      "min_gap_s": 4.5,
      "auto_start_s": 2,
      "auto_extra_gap_s": 2.5,
      "lock_split": true,
      "min_scale": 1,
      "reset_on_cut": true
    },
    "timing": {
      "enabled": true,
      "max_hold_s": 6,
      "max_absence_s": 4,
      "graphic_delay_s": 0
    },
    "broll": {
      "enabled": true,
      "min_s": 5,
      "max_s": 20
    },
    "split": {
      "enabled": true,
      "min_s": 5,
      "recommended_max_s": 12,
      "top_px": 940,
      "media_px": 920,
      "feather": [0.48, 0.58, 0.68],
      "filter": "brightness(0.86) contrast(1.05) saturate(1.04)"
    },
    "caption": {
      "enabled": true,
      "style": "discreta",
      "size_px": 66,
      "y_px": 1280,
      "max_lines": 1,
      "max_words": 3,
      "max_chars": 22,
      "min_size_px": 40,
      "margin_px": 145
    },
    "identity": {
      "font": "PoppinsBold",
      "fallback_font": "Montserrat",
      "paper": "#FEF9F3",
      "ink": "#2A241E",
      "accent": "#E6D2A8",
      "caption": "#F7F4EE",
      "logo": "",
      "watermark": "",
      "tone": "neutro"
    },
    "grade": {
      "enabled": true,
      "preset": "natural",
      "quote_filter": "grayscale(1) contrast(1.18) brightness(0.90)"
    },
    "mask": {
      "enabled": true,
      "keep": ["person", "microphone", "microphone stand"]
    },
    "qa": {
      "safe_box": [140, 230, 940, 1530],
      "silence_s": 0.25,
      "black_s": 0.1,
      "lufs": -14,
      "tolerance_lu": 1.5,
      "peak_dbtp": -1,
      "normalize": true,
      "normalize_tp": -1.5,
      "ignore_tail_silence": true
    },
    "audio": {
      "enabled": false
    }
  },
  "skill_refs": [],
  "motion_modules": ["split-3layer@2.0.0", "kinetic-headline@1.0.0"],
  "editorial_notes": ["Manter o narrador visível e a legenda discreta."]
}
```

### 7.3 edit-preset · pulso-3d

```json
{
  "schema_version": 1,
  "type": "edit-preset",
  "id": "pulso-3d",
  "version": "1.0.0",
  "category": "promo_musical",
  "locked_params": ["/caption/style"],
  "reference_revisions": ["ref-demo@1.0.0#r1"],
  "engine_params": {
    "canvas": {
      "width": 1920,
      "height": 1080,
      "fps": 30
    },
    "identity": {
      "font": "Montserrat",
      "fallback_font": "Arial",
      "paper": "#111111",
      "ink": "#FFFFFF",
      "accent": "#FFAA00",
      "caption": "#FFAA00",
      "logo": "",
      "watermark": "",
      "tone": "neutro"
    },
    "caption": {
      "enabled": true,
      "style": "behind_subject",
      "size_px": 148,
      "y_px": 540,
      "max_lines": 1,
      "max_words": 3,
      "max_chars": 18,
      "min_size_px": 60,
      "margin_px": 110
    },
    "camera": {
      "allow_return": true,
      "min_duration_s": 0.1,
      "duration_s": 0.2,
      "scale_from": 1,
      "scale_peak": 1.08,
      "ease": "power2.out",
      "min_gap_s": 0.1,
      "auto_start_s": 0,
      "auto_extra_gap_s": 0,
      "lock_split": false,
      "min_scale": 1,
      "reset_on_cut": true
    },
    "cuts": {
      "style": "dynamic"
    },
    "timing": {
      "enabled": true,
      "graphic_delay_s": 0.2,
      "max_hold_s": 3,
      "max_absence_s": 10
    },
    "mask": {
      "enabled": true,
      "keep": ["person", "instrument"]
    },
    "qa": {
      "safe_box": [96, 54, 1824, 1026],
      "silence_s": 1,
      "black_s": 0.3,
      "lufs": -14,
      "tolerance_lu": 1.5,
      "peak_dbtp": -1,
      "normalize": true,
      "normalize_tp": -1.5,
      "ignore_tail_silence": false
    },
    "effects": ["light"],
    "split": {
      "enabled": false
    },
    "broll": {
      "enabled": false
    },
    "grade": {
      "enabled": false
    },
    "audio": {
      "enabled": false
    }
  },
  "skill_refs": [
    {
      "ref": "text-behind-subject@1.0.0",
      "inputs": {
        "depth_px": 12
      }
    }
  ],
  "motion_modules": ["text-behind-subject@1.0.0", "beat-zoom-pulse@1.0.0"],
  "editorial_notes": ["Revisar o contorno de mãos e instrumentos nas oclusões."]
}
```

### 7.4 Brand-Kit · identidade e preferências por categoria

```json
{
  "schema_version": 1,
  "type": "Brand-Kit",
  "id": "cliente-z",
  "version": "2.0.0",
  "identity_tokens": {
    "font": "PoppinsBold",
    "accent": "#99CFFF",
    "logo": "brand/logo.svg",
    "watermark": "brand/mark.svg",
    "tone": "direto"
  },
  "editorial_defaults": {
    "talking_head": {
      "caption": {
        "style": "discreta",
        "size_px": 66,
        "y_px": 1280
      },
      "camera": {
        "allow_return": false
      },
      "cuts": {
        "style": "steady"
      }
    },
    "promo_musical": {
      "caption": {
        "style": "discreta",
        "max_lines": 2,
        "size_px": 90
      }
    },
    "podcast": {
      "camera": {
        "allow_return": false
      }
    },
    "institucional": {
      "cuts": {
        "style": "steady"
      }
    }
  }
}
```

### 7.5 manifest.json · skill instalada

```json
{
  "schema_version": 1,
  "id": "text-behind-subject",
  "version": "1.0.0",
  "summary": "Oclusão tipográfica por máscara alfa",
  "tags": ["depth", "type"],
  "origin": {
    "git": "https://example.org/media8/type.git",
    "commit": "ffffffffffffffffffffffffffffffffffffffff",
    "license": "MIT"
  },
  "render_profile": "webgl-light",
  "host_scripts_policy": "disabled",
  "instructions": "SKILL.md",
  "bridge": "m8-bridge.md",
  "runtime_files": [
    {
      "path": "runtime/depth.js",
      "sha256": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    }
  ],
  "references": ["references/masks.md"],
  "examples": ["examples/portrait/index.html"],
  "inputs_schema": {
    "type": "object",
    "additionalProperties": false,
    "required": ["depth_px"],
    "properties": {
      "depth_px": {
        "type": "integer",
        "minimum": 1,
        "maximum": 128
      }
    }
  }
}
```

### 7.6 recipe/resolved-config.json · resultado e procedência

```json
{
  "schema_version": 1,
  "project_id": "demo-02",
  "revision": 3,
  "category": "promo_musical",
  "selection": "explicit",
  "edit_preset": "pulso-3d@1.0.0",
  "brand_kit": "cliente-z@2.0.0",
  "evidence": ["ref-demo@1.0.0#r1"],
  "skills_used": [
    {
      "ref": "text-behind-subject@1.0.0",
      "inputs": {
        "depth_px": 12
      }
    }
  ],
  "motion_modules": ["text-behind-subject@1.0.0", "beat-zoom-pulse@1.0.0"],
  "render_profile": "webgl-light",
  "inputs_manifest": "inputs-r3.json",
  "events": "events-r3.json",
  "overrides": {
    "timing": {
      "graphic_delay_s": 0
    },
    "qa": {
      "normalize": false
    },
    "effects": []
  },
  "override_reason": "Pedido do editor para entrada imediata, sem normalização ou efeitos adicionais.",
  "effective": {
    "canvas": {
      "width": 1920,
      "height": 1080,
      "fps": 30
    },
    "identity": {
      "font": "PoppinsBold",
      "fallback_font": "Arial",
      "paper": "#111111",
      "ink": "#FFFFFF",
      "accent": "#99CFFF",
      "caption": "#FFAA00",
      "logo": "brand/logo.svg",
      "watermark": "brand/mark.svg",
      "tone": "direto"
    },
    "caption": {
      "enabled": true,
      "style": "behind_subject",
      "size_px": 90,
      "y_px": 540,
      "max_lines": 2,
      "max_words": 3,
      "max_chars": 18,
      "min_size_px": 60,
      "margin_px": 110
    },
    "camera": {
      "allow_return": true,
      "min_duration_s": 0.1,
      "duration_s": 0.2,
      "scale_from": 1,
      "scale_peak": 1.08,
      "ease": "power2.out",
      "min_gap_s": 0.1,
      "auto_start_s": 0,
      "auto_extra_gap_s": 0,
      "lock_split": false,
      "min_scale": 1,
      "reset_on_cut": true
    },
    "cuts": {
      "style": "dynamic"
    },
    "timing": {
      "enabled": true,
      "graphic_delay_s": 0,
      "max_hold_s": 3,
      "max_absence_s": 10
    },
    "mask": {
      "enabled": true,
      "keep": ["person", "instrument"]
    },
    "qa": {
      "safe_box": [96, 54, 1824, 1026],
      "silence_s": 1,
      "black_s": 0.3,
      "lufs": -14,
      "tolerance_lu": 1.5,
      "peak_dbtp": -1,
      "normalize": false,
      "normalize_tp": -1.5,
      "ignore_tail_silence": false
    },
    "effects": [],
    "split": {
      "enabled": false
    },
    "broll": {
      "enabled": false
    },
    "grade": {
      "enabled": false
    },
    "audio": {
      "enabled": false
    }
  },
  "field_provenance": {
    "/canvas/width": "pulso-3d@1.0.0#/engine_params/canvas/width",
    "/canvas/height": "pulso-3d@1.0.0#/engine_params/canvas/height",
    "/canvas/fps": "pulso-3d@1.0.0#/engine_params/canvas/fps",
    "/identity/font": "cliente-z@2.0.0#/identity_tokens/font",
    "/identity/fallback_font": "pulso-3d@1.0.0#/engine_params/identity/fallback_font",
    "/identity/paper": "pulso-3d@1.0.0#/engine_params/identity/paper",
    "/identity/ink": "pulso-3d@1.0.0#/engine_params/identity/ink",
    "/identity/accent": "cliente-z@2.0.0#/identity_tokens/accent",
    "/identity/caption": "pulso-3d@1.0.0#/engine_params/identity/caption",
    "/identity/logo": "cliente-z@2.0.0#/identity_tokens/logo",
    "/identity/watermark": "cliente-z@2.0.0#/identity_tokens/watermark",
    "/identity/tone": "cliente-z@2.0.0#/identity_tokens/tone",
    "/caption/enabled": "pulso-3d@1.0.0#/engine_params/caption/enabled",
    "/caption/style": "pulso-3d@1.0.0#/engine_params/caption/style",
    "/caption/size_px": "cliente-z@2.0.0#/editorial_defaults/promo_musical/caption/size_px",
    "/caption/y_px": "pulso-3d@1.0.0#/engine_params/caption/y_px",
    "/caption/max_lines": "cliente-z@2.0.0#/editorial_defaults/promo_musical/caption/max_lines",
    "/caption/max_words": "pulso-3d@1.0.0#/engine_params/caption/max_words",
    "/caption/max_chars": "pulso-3d@1.0.0#/engine_params/caption/max_chars",
    "/caption/min_size_px": "pulso-3d@1.0.0#/engine_params/caption/min_size_px",
    "/caption/margin_px": "pulso-3d@1.0.0#/engine_params/caption/margin_px",
    "/camera/allow_return": "pulso-3d@1.0.0#/engine_params/camera/allow_return",
    "/camera/min_duration_s": "pulso-3d@1.0.0#/engine_params/camera/min_duration_s",
    "/camera/duration_s": "pulso-3d@1.0.0#/engine_params/camera/duration_s",
    "/camera/scale_from": "pulso-3d@1.0.0#/engine_params/camera/scale_from",
    "/camera/scale_peak": "pulso-3d@1.0.0#/engine_params/camera/scale_peak",
    "/camera/ease": "pulso-3d@1.0.0#/engine_params/camera/ease",
    "/camera/min_gap_s": "pulso-3d@1.0.0#/engine_params/camera/min_gap_s",
    "/camera/auto_start_s": "pulso-3d@1.0.0#/engine_params/camera/auto_start_s",
    "/camera/auto_extra_gap_s": "pulso-3d@1.0.0#/engine_params/camera/auto_extra_gap_s",
    "/camera/lock_split": "pulso-3d@1.0.0#/engine_params/camera/lock_split",
    "/camera/min_scale": "pulso-3d@1.0.0#/engine_params/camera/min_scale",
    "/camera/reset_on_cut": "pulso-3d@1.0.0#/engine_params/camera/reset_on_cut",
    "/cuts/style": "pulso-3d@1.0.0#/engine_params/cuts/style",
    "/timing/enabled": "pulso-3d@1.0.0#/engine_params/timing/enabled",
    "/timing/graphic_delay_s": "overrides.json@3#/timing/graphic_delay_s",
    "/timing/max_hold_s": "pulso-3d@1.0.0#/engine_params/timing/max_hold_s",
    "/timing/max_absence_s": "pulso-3d@1.0.0#/engine_params/timing/max_absence_s",
    "/mask/enabled": "pulso-3d@1.0.0#/engine_params/mask/enabled",
    "/mask/keep": "pulso-3d@1.0.0#/engine_params/mask/keep",
    "/qa/safe_box": "pulso-3d@1.0.0#/engine_params/qa/safe_box",
    "/qa/silence_s": "pulso-3d@1.0.0#/engine_params/qa/silence_s",
    "/qa/black_s": "pulso-3d@1.0.0#/engine_params/qa/black_s",
    "/qa/lufs": "pulso-3d@1.0.0#/engine_params/qa/lufs",
    "/qa/tolerance_lu": "pulso-3d@1.0.0#/engine_params/qa/tolerance_lu",
    "/qa/peak_dbtp": "pulso-3d@1.0.0#/engine_params/qa/peak_dbtp",
    "/qa/normalize": "overrides.json@3#/qa/normalize",
    "/qa/normalize_tp": "pulso-3d@1.0.0#/engine_params/qa/normalize_tp",
    "/qa/ignore_tail_silence": "pulso-3d@1.0.0#/engine_params/qa/ignore_tail_silence",
    "/effects": "overrides.json@3#/effects",
    "/split/enabled": "pulso-3d@1.0.0#/engine_params/split/enabled",
    "/broll/enabled": "pulso-3d@1.0.0#/engine_params/broll/enabled",
    "/grade/enabled": "pulso-3d@1.0.0#/engine_params/grade/enabled",
    "/audio/enabled": "pulso-3d@1.0.0#/engine_params/audio/enabled"
  },
  "discarded": {
    "/identity/font": [
      {
        "source": "pulso-3d@1.0.0#/engine_params/identity/font",
        "value": "Montserrat",
        "reason": "identity_tokens"
      }
    ],
    "/identity/accent": [
      {
        "source": "pulso-3d@1.0.0#/engine_params/identity/accent",
        "value": "#FFAA00",
        "reason": "identity_tokens"
      }
    ],
    "/identity/logo": [
      {
        "source": "pulso-3d@1.0.0#/engine_params/identity/logo",
        "value": "",
        "reason": "identity_tokens"
      }
    ],
    "/identity/watermark": [
      {
        "source": "pulso-3d@1.0.0#/engine_params/identity/watermark",
        "value": "",
        "reason": "identity_tokens"
      }
    ],
    "/identity/tone": [
      {
        "source": "pulso-3d@1.0.0#/engine_params/identity/tone",
        "value": "neutro",
        "reason": "identity_tokens"
      }
    ],
    "/caption/style": [
      {
        "source": "cliente-z@2.0.0#/editorial_defaults/talking_head/caption/style",
        "value": "discreta",
        "reason": "category_mismatch"
      },
      {
        "source": "cliente-z@2.0.0#/editorial_defaults/promo_musical/caption/style",
        "value": "discreta",
        "reason": "locked_params"
      }
    ],
    "/caption/size_px": [
      {
        "source": "cliente-z@2.0.0#/editorial_defaults/talking_head/caption/size_px",
        "value": 66,
        "reason": "category_mismatch"
      },
      {
        "source": "pulso-3d@1.0.0#/engine_params/caption/size_px",
        "value": 148,
        "reason": "editorial_defaults"
      }
    ],
    "/caption/y_px": [
      {
        "source": "cliente-z@2.0.0#/editorial_defaults/talking_head/caption/y_px",
        "value": 1280,
        "reason": "category_mismatch"
      }
    ],
    "/camera/allow_return": [
      {
        "source": "cliente-z@2.0.0#/editorial_defaults/talking_head/camera/allow_return",
        "value": false,
        "reason": "category_mismatch"
      },
      {
        "source": "cliente-z@2.0.0#/editorial_defaults/podcast/camera/allow_return",
        "value": false,
        "reason": "category_mismatch"
      }
    ],
    "/cuts/style": [
      {
        "source": "cliente-z@2.0.0#/editorial_defaults/talking_head/cuts/style",
        "value": "steady",
        "reason": "category_mismatch"
      },
      {
        "source": "cliente-z@2.0.0#/editorial_defaults/institucional/cuts/style",
        "value": "steady",
        "reason": "category_mismatch"
      }
    ],
    "/caption/max_lines": [
      {
        "source": "pulso-3d@1.0.0#/engine_params/caption/max_lines",
        "value": 1,
        "reason": "editorial_defaults"
      }
    ],
    "/timing/graphic_delay_s": [
      {
        "source": "pulso-3d@1.0.0#/engine_params/timing/graphic_delay_s",
        "value": 0.2,
        "reason": "project_override"
      }
    ],
    "/qa/normalize": [
      {
        "source": "pulso-3d@1.0.0#/engine_params/qa/normalize",
        "value": true,
        "reason": "project_override"
      }
    ],
    "/effects": [
      {
        "source": "pulso-3d@1.0.0#/engine_params/effects",
        "value": ["light"],
        "reason": "project_override"
      }
    ]
  },
  "locked_params": ["/caption/style"]
}
```

No exemplo, `inputs-r3.json` fixa hashes dos documentos, assets, exemplos, runtime e módulos, além das versões do compilador e do renderer. `events-r3.json` é a cópia imutável do mapa de eventos da revisão 3. O bloco `talking_head` é ignorado. Em `promo_musical`, a trava protege `behind_subject` contra `discreta`, e o kit troca 148 px por 90 px e uma linha por duas. Os cinco tokens do cliente vencem. Os três overrides preservam `0`, `false` e `[]`. Em `discarded`, `category_mismatch` indica escopo incompatível, `locked_params` identifica a trava e os demais motivos nomeiam a origem vencedora.

## 8. Inventário editorial e destinos da migração

Todos os valores editoriais abaixo passam a dados do registro `media8-preset-v1`. Os caminhos são relativos a `engine_params`. O exemplo da seção 7.2 representa uma instância válida. A migração deve levantar também as variantes de cada template e helper, registrar os valores observados e verificar a saída antiga antes de remover cada literal. As chaves de variantes abaixo estendem o schema tipado dos blocos indicados.

| Origem verificada | Comportamento e risco | Destino e alteração exigida |
|---|---|---|
| `brand_kits.py:13,93`, `schemas.py:122`, cliente `m8.py:827` | Defaults Padrão Ouro v2, herança de kit, fallback `consultorio-elegancia`, kit local e possível injeção de `M8_DEFAULT_BRAND_KIT` | Migrar valores visuais efetivos para `identity`, `caption`, `grade` e demais blocos. Eliminar seleção implícita do consultório. Tratar seleção legada explicitamente na migração de cada receita. No cliente novo omitir kit ausente |
| `scene_builder.py:34`, `camera_captions.py:190,419` | Volta rejeitada, duração mínima 450 ms, escala inicial 1 e piso de escala, intervalo automático de pelo menos 4,5 s, início em 2 s, acréscimo de 2,5 s, bloqueios em split e resets nos cortes | `camera.{allow_return,min_duration_s,scale_from,scale_peak,min_gap_s,auto_start_s,auto_extra_gap_s,lock_split}` e políticas de reset, escala mínima, interpolação e margens. Resolver tanto no validador quanto no gerador |
| `scene_builder.py:53`, `schemas.py:55`, `asset_curator.py:296` | Fatiador e HTTP limitam B-roll a 5–20 s. Split usa mínimo 5 s com `allow_short_split` e máximo 12 s apenas declarado. Ausência do narrador limitada a 4 s em certos tipos e final sustentado a 6 s | `broll.min_s/max_s`, `split.min_s/recommended_max_s`, `timing.max_absence_s/max_hold_s/graphic_delay_s`. Separar duração disponível, recomendação e veto editorial. Cobrir CLI e MCP |
| `scene_templates.py:28,134,322,407` | Viewport e subcomposições 1080 × 1920, faixa de 940 px, mídia 920 px, posição 44%, gradiente 48/58/68%, filtros, vinheta, P&B e tempos de entrada e saída | `canvas`, `split.top_px/media_px/feather/filter`, `split.object_position`, `grade.quote_filter` e `timing.transitions` por módulo. Dimensionar CSS e atributos HTML pelo viewport resolvido |
| `scene_builder.py:236,390`, `camera_captions.py:263,335`, `scene_templates.py` | Legenda discreta 66 px, y 1280, 22 caracteres e 3 palavras, linha única, largura segura 780, candidatos 1400/1140, piso de 40 px, margens 145, fontes PoppinsBold, Montserrat e TimesBoldItalic, cores, sombras, contorno de 10 px e pesos | `caption` inclui limites, posições alternativas, margens, pesos, sombras e contorno. `identity` recebe famílias e paleta. Compartilhar `qa.safe_box` e offsets com posicionamento e OCR |
| `clients.py:171`, `api.py:527`, `mcp_gateway.py:143` | Lista própria de pessoa, microfone e suporte no removedor, parâmetros diferentes entre as interfaces | `mask.keep`, `mask.exclude`, acabamento de bordas e seleções locais da cena. Distinguir `[]` de ausência e propagar até prévia e processamento |
| `wave_cutter.py:87`, `camera_captions.py`, `qa_gate.py`, `api.py:709`, `mcp_gateway.py:230` | Grade natural, tratamento de voz e efeitos, ganhos e ajuste automático de volume no render integrado | `grade.preset`, `audio.voice`, `audio.sfx`, `qa.normalize`. Transportar os valores até os helpers e respeitar escolha explícita em todos os caminhos |
| `vendor_helpers/portao.py:39`, `respiros.py:28` | Zona 9:16 [140,230,940,1530], silêncio 0,25 s, exceção de fim da fala, preto 0,1 s, −14 LUFS ±1,5, pico −1 dBTP, normalização com alvo de pico −1,5 | `qa.safe_box/silence_s/black_s/lufs/tolerance_lu/peak_dbtp/normalize/normalize_tp`, política de fim de fala, severidades e intervalos intencionais. Manter medições mesmo com exceção |

## 9. Integração e migração

**Base conferida por leitura de código.** Engine `5834436`, cliente `023c88b`. Os exemplos e as novas rotas deste plano são contratos de destino. O código atual recebe `spec` aberto em `SceneCompileRequest` e usa `force_unlocked_only`. A CLI `compile --spec` envia o corpo para `POST /v1/projects/{id}/scene-compile`. `m8_scene_compile_hyperframes` chama o mesmo compilador. Manter essas entradas e validar os novos blocos por versão antes de produzir arquivos. A compilação antiga escreve `recipe/project.spec.json` e `hf/`. Publicar receita, eventos e HTML de forma consistente e guardar o último conjunto válido se a revisão falhar.

- **Legado.** Importar `colors`, `fonts`, `rules`, `inherits`, `recipe/brand-kit.json` e `overrides.json` preservando origem e versões. Mapear apenas identidade comprovada para tokens e classificar preferências por categoria. Quando a categoria ou o valor herdado forem ambíguos, manter o resultado anterior na receita legada e solicitar revisão antes de publicar preferências globais. Preservar histórico de feedback, cenas bloqueadas e projetos recuperados de WARM/COLD. Fixar dependências antes de trocar o padrão.
- **Paridade.** Evoluir `POST/PATCH /v1/library/brand-kits`, `brand-kit-save --from-json`, `brand-kit-evolve --patch-json`, feedback e ferramentas MCP para os dois blocos. Hoje o cliente filtra campos em mudanças e o modelo atual usa `colors/fonts/rules`. Migrar a orientação em `editar-video-m8/SKILL.md` que hoje associa referência nova à gravação de kit. Ampliar os catálogos REST em `/v1/library/ref-profiles` e `/v1/library/edit-presets` com leitura por revisão, seleção via spec e acesso equivalente por MCP/CLI. Reservar mudança do ID padrão a comando administrativo auditado.
### Decisões Fechadas para a Fase 1

1. **Categoria e legado.** Aplicar `editorial_defaults[category]` sobre campos destravados e respeitar `locked_params`. Para kits antigos sem categoria, migrar automaticamente apenas `identity_tokens` comprovados. Preservar as regras anteriores nas receitas legadas para recompilação fiel. Exigir classificação humana da categoria antes de publicá-las em `editorial_defaults`.
2. **Visão.** O agente orquestrador inspeciona os artefatos de API/MCP e devolve o parecer para `recipe/visual-qa.json`. Zero VRAM adicional para VLM local. Hook externo apenas em `autopilot` headless sem agente com visão. Em dúvida, `review` libera o Studio com alerta. Em `autopilot`, pendência crítica ou máscara ou legibilidade inconclusiva interrompem a entrega antes do render final.
3. **Governança.** Reservar `skills_install`, seed, aprovação de `m8-bridge.md` e mudança de `default_edit_preset_id` ao administrador autenticado na CLI ou endpoint administrativo. O acesso MCP ao Skill Registry é estritamente de leitura, limitado a `skills_list` e `skills_read`.
4. **REA.** TTL do job ≥ 30 minutos para retentativa idempotente em falha de disco ou rede antes de `DELETE /v1/jobs/{job_id}`. Liberar a GPU ao concluir a inferência. Download do `breakdown.json`, cópia dos artefatos e validação SHA-256 no staging ocorrem fora do `gpu-lock`.
5. **Capacidade.** Manter `SCHEDULER_MAX_RENDER_HF=1` como default seguro no código e `SCHEDULER_MAX_RENDER_HF=2` explícito no `.env` de produção do Havenox-PC. Toda receita `webgl-heavy` reduz a concorrência de 2 para 1. A calibração de RAM e timeout é critério da Fase 3 antes de liberar WebGL pesado em produção.

- **Dependências reais.** `clients.py` hoje envia `projectDir`, `format`, `quality`, `fps` e `gpu` para `/render/stream`. A classificação por receita ainda precisa chegar ao scheduler. `scheduler.py` usa custos por serviço. A análise de áudio do REA expõe medições e calcula onsets internamente. Confirmar a disponibilidade de todos os eventos discretos. A prévia de máscara existe no serviço satélite, enquanto o cliente da engine precisa integrar a chamada e o relatório visual.

## 10. Roadmap e aceite verificável

Cada fase entrega evidências reproduzíveis com IDs, revisões, saídas e resultado esperado. Os testes abaixo são planejados.

| Fase | Entrega | Prova de aceite |
|---|---|---|
| 1 · Resolução e migração | Biblioteca, schemas, preset comum, adaptador legado e inventário completo | Trocar o ID padrão sem alterar código. Compilar o mesmo registro por seleção automática e explícita e comparar `effective`. Conferir um único preset carregado, `0`, `false`, `[]`, campo ausente, kit ausente e erro de ID inválido. Reabrir projeto antigo após trocar o padrão e comparar HTML, timeline e frames aprovados. Conferir o exemplo 7.6 folha a folha, inclusive trava na mesma categoria, substituição de campos destravados e descarte de categorias diferentes. Testar categoria explícita do projeto e exceção à trava com motivo. Rejeitar bloco obrigatório ausente ou incompleto, aceitar `{"enabled": false}` em bloco opcional e detectar defaults escondidos executando com um único preset |
| 2 · Evidência | Persistência transacional e consulta do REA | Repetir link alternativo e upload renomeado. Conferir uma execução por análise compatível, duas variantes de qualidade, nova revisão para OCR ausente e chamadas simultâneas. Simular falha de download antes do DELETE, retomar e conferir todos os hashes após limpeza e arquivamento. Com apenas referência, rastrear decisões até overrides ou derivação. Comprovar TTL ≥ 30 min e lease liberado antes do primeiro download de artefatos |
| 3 · Registro central | Instalação administrativa, MCP, runtime e admissão | Instalar pacote Three.js fixado com exemplo `webgl-heavy`. Em chat novo, listar e ler via MCP e usá-lo na abertura sem copiar pastas nem alterar o preset. Capturar offline o mesmo frame em ordem direta e reversa, comparar pixels no mesmo ambiente e confirmar zero acesso externo. Rejeitar relógio livre, CDN, path inseguro e hooks. Observar `render_hf=2 → 1 → 2` no scheduler e RAM/timeout extras, inclusive recuperação após falha. Testar servidor com teto 1. Executar os ensaios de seed, portabilidade, vidro e calibração abaixo |
| 4 · Módulos e eventos | Composição, derivação e versões fixadas | Exercitar `pulso-3d` com duas músicas e gravações distintas, usando mapas de análise independentes de cada faixa. Conferir as âncoras musicais contra as medições de cada entrada e inspecionar separadamente as prévias visuais silenciosas. Testar palavra repetida, evento ausente, material trocado e reabertura com versão nova da skill disponível. Verificar que o derivado preserva o pai |
| 5 · QA visual | Dois checkpoints e correção limitada | Introduzir máscara com mão ou instrumento cortado e um título ilegível. Comprovar inspeção do PNG antes do MatAnyone 2, folha pós-compilação, relatório antes do Studio e no máximo duas correções totais. Comparar hashes de cena `"locked": true` e assets antes/depois, testar falha persistente e indisponibilidade de visão. Comparar VRAM da RTX 5070 antes e durante a inspeção dos artefatos via MCP pelo agente, após liberar captura e segmentação. Exigir 0 MB adicionais para VLM local e parecer persistido. Simular máscara e legibilidade inconclusivas nos dois modos, conferir link com alerta em review e bloqueio antes do render final em autopilot |
| 6 · Validação transversal | Paridade REST, MCP e CLI | Comparar entrevista vertical e clipe horizontal com zoom curto, B-roll de 2 s e pausa intencional. Inspecionar contrato, serviço, HTML, frames e QA. Para `pulso-3d` com kit de vídeo falado, manter fonte e cores do cliente, tipografia 3D, cortes e câmera do método. Verificar que nenhum valor 66 px/y 1280 vazou do formato falado. Testar a exceção de marca explicitamente pedida |

### Ensaios obrigatórios da Fase 3

- **Seed.** Partir da biblioteca vazia. Instalar duas vezes o mesmo `library-seed.json` e conferir exatamente as oito IDs da seção 4 em `D:\M8StudioData\library\skills\`. Conferir os cinco campos do catálogo e só duas ferramentas de leitura do registry via MCP. Verificar aprovação administrativa e correlacionar cada render de exemplo com job e lease do `ResourceScheduler` sob `gpu-lock`.
- **Vidro.** Renderizar de fato `apple-liquid-glass@1.0.0` com `liquid-glass-card@1.0.0` em `dom-2d` no renderer. Comparar frames de fundo móvel com e sem deslocamento, inspecionar bordas e contraste. Confirmar dois renders leves simultâneos sob teto 2 e rejeição de vidro sobre vidro.
- **Portabilidade.** Verificar arquivos regulares e hashes em `hf/assets/skills/`, transitar `HOT → WARM → HOT` via RustFS e repetir as verificações após restauração. Abrir no Studio e renderizar offline pelos bind mounts com a biblioteca de origem indisponível.
- **Benchmark único de calibração.** Fixar uma cena Three.js r186 de `threejs-scene-motion` em `webgl-heavy`, seed, hashes de assets, versão do Chromium e renderer, viewport, FPS e duração. Executar no `hf-renderer` em WSL2 com 16 GB de RAM, um aquecimento e três repetições idênticas sob exclusividade. Registrar memória inicial, pico de RAM, duração total e pior latência de captura por rodada. Publicar no relatório a reserva extra em MB sobre o custo normal e o timeout em segundos com margem documentada. Repetir a cena com os limites calibrados e fila concorrente. Exigir ausência de OOM e timeout e restauração do teto antes da liberação em produção.

## Fontes para a implementação

- [Resolução de kits](../../src/media8_engine/brand_kits.py) · [Schemas atuais](../../src/media8_engine/schemas.py) · [Compilador](../../src/media8_engine/scene_builder.py) · [Templates](../../src/media8_engine/scene_templates.py).
- [CLI](G:/DEV/Media8/media8-engine-client/m8.py) · [Fluxo do agente](G:/DEV/Media8/media8-engine-client/.agents/skills/editar-video-m8/SKILL.md) · [Skill Pulso 3D](../../.agents/skills/pulso-3d/SKILL.md) · [Ficha de Flash](../../.agents/skills/pulso-3d/references/flash-npor.md).
- [Clientes HTTP](../../src/media8_engine/clients.py) · [Scheduler](../../src/media8_engine/scheduler.py) · [QA](../../vendor_helpers/portao.py).
- [REA](../../../../Havenox-PC/servicos/rea-video.md) · [Prévia de máscara](../../../../Havenox-PC/servicos/background-remover.md) · [HyperFrames e WSL2](../../../../Havenox-PC/servicos/hyperframes.md) · [Serviço Media8](../../../../Havenox-PC/servicos/media8-engine.md).
