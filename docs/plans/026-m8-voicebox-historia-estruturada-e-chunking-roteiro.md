# Plano 026 — História Estruturada no `m8-voicebox` (Chunking PT-BR de Roteiros Longos, Seleção de Vozes, Auto-Ripple e API/MCP)

- **Status:** Concluído (`2026-12-19`) · [Estudo de Caso](../implementations/plano-026-m8-voicebox-historia-estruturada.md)
- **Prioridade:** `P1`
- **Data:** `2026-12-19`
- **Origem:** [`VB-001` — `m8-voicebox/docs/BACKLOG.md`](../../../m8-voicebox/docs/BACKLOG.md#vb-001--roteiro-em-lote-nas-histórias-script-to-story-chunker--pré-render-seleção-de-vozes-e-fila-sequencial)
- **Repositórios afetados:**
  - `G:\DEV\Media8\m8-voicebox` (`0.2.0` → **`0.3.0`**)
  - `G:\DEV\Media8\media8-engine` (`1.12.1` → **`1.13.0`**)
  - Documentação operacional do host: `G:\DEV\Havenox-PC` (`servicos/m8-voicebox.md` + `docs/logs/action-log.md`)
- **Pré-requisito de cutover (regra inegociável):** qualquer recriação de container (`m8-voicebox` ou `media8-engine`) **somente** pode ocorrer após duas checagens consecutivas de ociosidade total em `GET http://localhost:8780/v1/scheduler` (`active == []` e `waiting == 0`, `0` jobs ativos), backup de `.env`/SQLite e tags Docker `rollback-pre-plano026`.

---

## 1. Contexto, Escopo e Decisões Arquiteturais (`ADRs 026.1–026.7`)

Hoje a tela **Histórias** (`/stories`) foi desenhada para compor poucos clipes já renderizados via `FloatingGenerateBox` (inserção guiada pelo navegador via SSE individual). Para roteiros gigantes (**25.000+ caracteres**, ~80–120 falas), esse desenho apresenta 4 limitações estruturais:

1. `story_items` exige `generation_id NOT NULL` (`INNER JOIN` em `get_story()` e `duration > 0` em playback/timeline/export).
2. A inserção na história acontece no cliente via um `EventSource` por geração (estoura o limite de 6 conexões HTTP/1.1 e perde itens se a aba fechar).
3. `POST /generate/{id}/regenerate` não permite trocar voz (`profile_id`), motor (`engine`) nem editar o texto do bloco mantendo o lugar na timeline.
4. `backend/utils/chunked_tts.py` corta apenas por teto bruto (`800 chars`), não possui abreviações PT-BR e não aplica gate mínimo de frases/caracteres.

### ADR-026.1 — Isolamento Total de `Histórias` (`/stories`) via Novo Menu Lateral (`História Estruturada` em `/scripts`)
- **Decisão:** **zero modificação** no comportamento visual ou lógico de `/stories`. `StoriesTab.tsx`, `StoryContent.tsx`, `StoryChatItem.tsx` e `StoryList.tsx` permanecem intactos.
- **Implementação:** criar um novo item no menu lateral (`Sidebar.tsx` + `router.tsx`), logo abaixo de `Histórias`, com ícone `ScrollText` e rota **`/scripts`** (`História Estruturada`).
- **Reuso inteligente:** reaproveitar os motores consolidados **`StoryTrackEditor`** (timeline inferior multipista, zoom, trim/split, export) e **`useStoryPlayback`** (áudio sample-accurate Web Audio) em `AppFrame.tsx`, sem montar a `FloatingGenerateBox` nessa rota para maximizar área útil.

### ADR-026.2 — Tabelas Estritamente Aditivas + *Backing `Story`* `1:1` (`Zero-Breaking Rollback`)
- **Decisão:** nenhuma tabela upstream (`stories`, `story_items`, `generations`, `profiles`) recebe `ALTER TABLE`.
- **Implementação:** criar duas tabelas aditivas idempotentes na inicialização via `m8_satellite/structured_stories/db.py` (`structured_scripts` e `structured_script_blocks`).
- **Ligação `1:1` com `stories`:** cada `structured_scripts` cria automaticamente uma linha real em `stories` (`backing_story_id`), usada exclusivamente por baixo dos panos para hospedar os `story_items` renderizados. `stories.list_stories()` aplica apenas um filtro mínimo para omitir `id IN (SELECT backing_story_id FROM structured_scripts)` — mantendo `/stories` limpa.
- **Ganhos imediatos:** `StoryTrackEditor`, `useStoryPlayback`, `export_story_audio()` (WAV/MP3/M4B com capítulos automáticos) e a proteção contra coleta do `IdleReaper` (`story_gen_ids`) funcionam nativamente sem duplicação de código e com rollback seguro.

### ADR-026.3 — Algoritmo de Chunking PT-BR para Roteiros Longos (`25.000+ chars`) com Gate Mínimo
Novo módulo isolado `m8_satellite/structured_stories/chunker.py`, guiado por 4 regras estritas:

1. **Nunca cortar frase no meio:**
   - Quebra apenas em pontuação terminal real (`.`, `!`, `?`, `...`, `…` seguidos de fechamentos opcionais `”`, `"`, `'`, `)`, `]` e whitespace/fim de linha).
   - Protege abreviações PT-BR (`sr.`, `sra.`, `srta.`, `dr.`, `dra.`, `prof.`, `profa.`, `eng.`, `arq.`, `adv.`, `exmo.`, `v.sa.`, `obs.`, `p.ex.`, `pág.`, `cap.`, `art.`, `fig.`, `tel.`, `av.`, `al.`, `rod.`, `km.`, `nº.`, `vol.`, `ed.`, `ref.`, `etc.`) + EN (`mr.`, `mrs.`, `ms.`, `vs.`, `i.e.`, `e.g.`, `a.m.`, `p.m.`), decimais (`3.14`, `1.5`), siglas (`E.U.A.`, `U.S.A.`) e `[tags]` paralinguísticas (`[laugh]`, `[sigh]`).
2. **Gate Mínimo + Faixa Equilibrada (2–3 frases nem curtas nem longas):**
   - `min_chars = 160` (**gate mínimo**): mesmo que o bloco já tenha 3 frases curtas (ex.: *"Ele entrou. Olhou em volta. Silêncio."* = 37 chars), continua acumulando até atingir **`>= 160` chars** e só então fecha no próximo ponto final.
   - `max_sentences = 3`: após satisfazer `min_chars`, fecha o bloco ao atingir até 3 frases completas.
   - `soft_max_chars = 360`: se já passou de `min_chars` e somar a próxima frase empurraria o bloco além de `360` chars, fecha no ponto atual (gerando naturalmente blocos equilibrados de 2 frases médias).
   - `hard_max_chars = 750` (fallback de segurança): acionado **exclusivamente** se uma única frase patológica sem ponto final ultrapassar 750 chars — recua para fronteira de cláusula (`;`, `:`, `—`, `,`) e só em último caso espaço, jamais quebrando palavra ou `[tag]`.
3. **Turnos de diálogo / falantes e parágrafos:**
   - Quando `detect_speakers=true`, linhas iniciando com `<Nome>: <fala>` forçam troca de bloco e tentam casar `<Nome>` (case-insensitive) contra `VoiceProfile.name`; havendo match, removem o prefixo da fala e pré-atribuem o avatar/voz automaticamente.
   - Com `respect_paragraphs=true` (opcional), quebras duplas de parágrafo (`\n\n`) atuam como preferência de fechamento desde que `min_chars` tenha sido atingido (ou com troca explícita de falante).
4. **Tail-merge anti-bloco órfão:**
   - Se o último bloco (do mesmo falante) ficar com `< min_chars * 0.5` (`< 80` chars), mescla ao penúltimo bloco caso o total permaneça `<= soft_max_chars + 120` (`480` chars).
5. **Modo Opcional LLM Local (`Qwen3 0.6B` / `1.7B` ou `custom_llm_endpoint` OpenAI-compat):**
   - Fatiamento por janelas de parágrafos (`~1.500 chars/janela`) — nunca envia 25k chars de uma vez para um modelo pequeno.
   - Validação determinística de preservação textual (comparação normalizada contra a janela original): se o LLM omitir, resumir ou alterar palavras, aplica fallback automático para o chunker determinístico naquela janela.
   - Aciona `unload_llm_model()` imediatamente após o split para devolver 100% da VRAM antes do OmniVoice/Qwen-TTS rodar.

### ADR-026.4 — Auto-Ripple Determinístico da Timeline (`recalculate_script_timeline`)
- **Regra:** toda vez que um bloco é inserido, re-gerado (com duração diferente), reordenado, removido ou tem sua pausa editada, o backend executa `recalculate_script_timeline(script_id)` dentro da mesma transação SQLite:
  - Inicializa `cursor_ms = 0`.
  - Percorre todos os blocos com `story_item_id IS NOT NULL` em `ORDER BY position ASC`.
  - Calcula `effective_ms = max(0, int(round(gen.duration * 1000)) - item.trim_start_ms - item.trim_end_ms)`.
  - Grava `item.start_time_ms = cursor_ms` e avança `cursor_ms += effective_ms + (block.pause_after_ms if block.pause_after_ms is not None else script.default_gap_ms)`.
- **Exemplo prático (`default_gap_ms = 200 ms`):**
  - Se o bloco `#15` (`start = 42.000 ms`, `duration = 3.000 ms`) for re-gerado com novo áudio de `4.000 ms`, seu fim passa de `45.000 ms` para `46.000 ms`. O bloco `#16` (`45.200 ms` → **`46.200 ms`**) e todos os blocos posteriores (`#17..#N`) são deslocados automaticamente em `+1.000 ms`. Se o novo take ficar menor (`2.200 ms`), os posteriores recuam `-800 ms` fechando o espaço com exatamente `200 ms` de respiro.

### ADR-026.5 — Orquestração 100% Server-Side + Escala para `100+` Blocos
- **Zero dependência da aba do navegador:** o lote é enfileirado e concluído inteiramente no servidor (`task_queue.py`). Se o usuário fechar ou recarregar o browser no bloco `#12/95`, os demais continuam rodando e se encaixando na timeline.
- **Convivência justa na RTX 5070 (herança do Plano 020):** apenas o bloco `#1` entra na fila externa da `media8-engine` (`ResourceScheduler`). Entre um bloco e outro, o lease é liberado: se `hf-renderer` ou outro usuário entrar na fila, há FIFO justo sem esperar o roteiro inteiro acabar; enquanto não há concorrência externa, o modelo TTS (ex.: OmniVoice) permanece quente na VRAM entre blocos (`~1,5–2s/bloco`).
- **Falha parcial resiliente:** se o bloco `#34` falhar, os demais continuam; o `#34` permanece marcado como `failed` com mensagem de erro e botão de retry no próprio slot.
- **Frontend sem tempestade de conexões:**
  - `1` único polling leve (`GET /scripts/{id}` a cada `2.0s` apenas enquanto houver blocos `queued`/`waiting_gpu`/`generating`).
  - `useStoryPlayback.ts` recebe preload em fila com concorrência limitada (**máx. `6` fetches simultâneos**) para não travar o pool HTTP/1.1 em roteiros com 100+ clipes.

### ADR-026.6 — Paridade API REST + Tool MCP Dedicada `m8_voice_scripts`
- **Decisão:** criar uma tool MCP dedicada **`m8_voice_scripts`** na `media8-engine` (evitando inflar ainda mais os 28 parâmetros de `m8_voice_stories`) + rotas REST `/v1/voice/scripts/*`, suportando `async_job=true` + `request_id` (Plano 017) e exportação direta para projetos HOT via Portaria de Mídia.

### ADR-026.7 — Configurações Globais Padrão + Sobrescrita Personalizada por História (`2 níveis`)
- **Nível 1 — Padrões Globais (`Configurações → Histórias Estruturadas`, rota `/settings/structured-stories`):**
  - Tabela singleton aditiva `structured_story_settings` (`id = 1`) persistida no SQLite (`GET /scripts/settings`, `PUT /scripts/settings` + espelho `GET / PUT /v1/voice/scripts/settings` e `m8_voice_scripts(action="get_settings" | "update_settings")`).
  - Parâmetros editáveis globalmente:
    - `chunk_mode` (`"deterministic"` | `"llm"`, padrão `"deterministic"`),
    - `min_chars` (padrão `160`), `max_sentences` (padrão `3`), `soft_max_chars` (padrão `360`), `hard_max_chars` (padrão `750`),
    - `detect_speakers` (`true`), `respect_paragraphs` (`true`), `tail_merge` (`true`),
    - `default_gap_ms` (padrão `200`, intervalo `0–3000 ms`),
    - `default_profile_id` (opcional), `default_language` (herda `generation_settings.default_language`, padrão `pt-BR`), `default_engine` (opcional), `default_effects_preset_id` (opcional).
- **Nível 2 — Configurações Personalizadas por História (`use_custom_settings`):**
  - Por padrão, toda história estruturada herda os padrões globais (`use_custom_settings = 0`).
  - O operador (ou agente via API/MCP) pode ativar **Configurações personalizadas** para uma história específica (`use_custom_settings = 1`), sobrescrevendo qualquer um desses parâmetros **apenas naquela história**, com botão **Restaurar padrões globais** em 1 clique.
  - Alterar `default_gap_ms` de uma história dispara `recalculate_script_timeline()` automaticamente.

---

## 2. Diagrama de Arquitetura e Fluxo

```mermaid
flowchart TD
    U["Operador cola roteiro (25.000+ chars) ou Agente via API/MCP"] --> CH["chunker.py PT-BR<br/>Gate min_chars=160 · 2–3 frases · soft_max=360<br/>(opcional: LLM local janelado c/ fallback)"]
    CH --> DB["Tabelas aditivas SQLite<br/>structured_scripts (1:1 backing_story_id)<br/>structured_script_blocks (position 0..N, draft)"]
    DB --> UI["Menu /scripts (História Estruturada)<br/>Linhas compactas (~56px) · Avatar clicável · Seleção em lote"]
    UI -->|"POST /scripts/{id}/render"| TQ["task_queue.py (serial, server-side)<br/>Apenas #1 entra no GPU Lock da engine"]
    TQ --> ENG["media8-engine ResourceScheduler<br/>FIFO justo c/ hf-renderer · waiting_gpu protegido"]
    ENG --> GEN["TTS quente na RTX 5070<br/>(OmniVoice / Qwen / Kokoro...)"]
    GEN -->|"Callback server-side por bloco"| RIP["Cria/substitui StoryItem no slot exato<br/>+ recalculate_script_timeline() (Auto-Ripple)"]
    RIP --> TL["StoryTrackEditor inferior + useStoryPlayback<br/>(preload máx. 6 · export WAV/MP3/M4B ou Portaria)"]
    UI -.->|"Editar texto / trocar voz / re-gerar bloco #15"| REG["POST /scripts/{id}/blocks/{bid}/regenerate<br/>(substitui no mesmo slot + Auto-Ripple)"]
    REG -.-> TQ
```

---

## 3. Esquema de Dados e Contratos de API

### 3.1 Tabelas SQL Aditivas (`m8_satellite/structured_stories/db.py`)

```sql
CREATE TABLE IF NOT EXISTS structured_story_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    chunk_mode TEXT NOT NULL DEFAULT 'deterministic', -- deterministic|llm
    min_chars INTEGER NOT NULL DEFAULT 160,
    max_sentences INTEGER NOT NULL DEFAULT 3,
    soft_max_chars INTEGER NOT NULL DEFAULT 360,
    hard_max_chars INTEGER NOT NULL DEFAULT 750,
    detect_speakers INTEGER NOT NULL DEFAULT 1,
    respect_paragraphs INTEGER NOT NULL DEFAULT 1,
    tail_merge INTEGER NOT NULL DEFAULT 1,
    default_gap_ms INTEGER NOT NULL DEFAULT 200,
    default_profile_id TEXT,
    default_language TEXT NOT NULL DEFAULT 'pt-BR',
    default_engine TEXT,
    default_effects_preset_id TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS structured_scripts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    backing_story_id TEXT NOT NULL UNIQUE,
    use_custom_settings INTEGER NOT NULL DEFAULT 0,
    default_profile_id TEXT,
    default_language TEXT NOT NULL DEFAULT 'pt-BR',
    default_engine TEXT,
    default_model_size TEXT,
    default_effects_preset_id TEXT,
    default_gap_ms INTEGER NOT NULL DEFAULT 200,
    chunk_config_json TEXT NOT NULL DEFAULT '{}',
    raw_script TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (backing_story_id) REFERENCES stories(id)
);

CREATE TABLE IF NOT EXISTS structured_script_blocks (
    id TEXT PRIMARY KEY,
    script_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    text TEXT NOT NULL,
    speaker_label TEXT,
    profile_id TEXT,
    language TEXT NOT NULL DEFAULT 'pt-BR',
    engine TEXT,
    model_size TEXT,
    instruct TEXT,
    effects_preset_id TEXT,
    seed INTEGER,
    pause_after_ms INTEGER,
    status TEXT NOT NULL DEFAULT 'draft', -- draft|queued|waiting_gpu|generating|rendered|failed|cancelled
    generation_id TEXT,
    story_item_id TEXT,
    duration_sec REAL,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (script_id) REFERENCES structured_scripts(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_ssb_script_pos
    ON structured_script_blocks (script_id, position);
CREATE INDEX IF NOT EXISTS idx_ssb_generation
    ON structured_script_blocks (generation_id);
```

### 3.2 Contratos REST & MCP

| Operação | `m8-voicebox` (`:8795` / `:17493`) | `media8-engine` (`:8780`) | MCP `m8_voice_scripts` (`action`) |
| :--- | :--- | :--- | :--- |
| Ler / atualizar configurações globais padrão | `GET / PUT /scripts/settings` | `GET / PUT /v1/voice/scripts/settings` | `get_settings`, `update_settings` |
| Listar scripts | `GET /scripts` | `GET /v1/voice/scripts` | `list` |
| Criar script (+ split inicial opcional) | `POST /scripts` | `POST /v1/voice/scripts` | `create` |
| Detalhe completo (script + blocos + métricas) | `GET /scripts/{script_id}` | `GET /v1/voice/scripts/{script_id}` | `get` |
| Atualizar metadados / configurações personalizadas (`use_custom_settings`, `default_gap_ms`, `chunk_config`, voz/motor/idioma/efeito padrão; recalcula timeline se `default_gap_ms` mudar) | `PATCH /scripts/{script_id}` | `PATCH /v1/voice/scripts/{script_id}` | `update` |
| Excluir script (+ `backing_story_id`) | `DELETE /scripts/{script_id}` | `DELETE /v1/voice/scripts/{script_id}` | `delete` |
| Preview stateless de chunking | `POST /scripts/preview-split` | `POST /v1/voice/scripts/preview-split` | `preview_split` |
| Segmentar e gravar blocos (`replace` \| `append`) | `POST /scripts/{script_id}/split` | `POST /v1/voice/scripts/{script_id}/split` | `split` |
| Editar bloco (texto, voz, motor, pausa) | `PATCH /scripts/{script_id}/blocks/{block_id}` | `PATCH /v1/voice/scripts/{script_id}/blocks/{block_id}` | `update_block` |
| Alterar voz/motor/idioma/pausa em lote | `POST /scripts/{script_id}/blocks/bulk-update` | `POST /v1/voice/scripts/{script_id}/blocks/bulk-update` | `bulk_update` |
| Dividir / mesclar / reordenar / excluir bloco | `POST .../blocks/{bid}/split`, `POST .../merge`, `PUT .../blocks/reorder`, `DELETE .../blocks/{bid}` | Espelho `/v1/voice/scripts/...` | `split_block`, `merge_blocks`, `reorder`, `delete_block` |
| Enfileirar renderização (`all_pending` \| `block_ids`) | `POST /scripts/{script_id}/render` | `POST /v1/voice/scripts/{script_id}/render` *(suporta `async_job` + `request_id`)* | `render` |
| Cancelar blocos pendentes/em espera | `POST /scripts/{script_id}/cancel` | `POST /v1/voice/scripts/{script_id}/cancel` | `cancel` |
| **Re-gerar bloco no slot (com Auto-Ripple)** | `POST /scripts/{script_id}/blocks/{block_id}/regenerate` | `POST /v1/voice/scripts/{script_id}/blocks/{block_id}/regenerate` *(aceita `text`, `profile_id`, `engine`, `seed`, `instruct`)* | `regenerate_block` |
| Exportar timeline final (WAV/MP3/M4B) | `GET /scripts/{script_id}/export-audio` | `POST /v1/voice/scripts/{script_id}/export` *(Portaria + `project_id`)* | `export` |

---

## 4. Design de UI de Alta Densidade (`app/src/components/StructuredStoriesTab/`)

Projetado especificamente para roteiros longos (80–120+ blocos legíveis sem rolagem infinita excessiva):

- **Subpágina de Configurações (`Configurações → Histórias Estruturadas`, rota `/settings/structured-stories`):**
  - Novo componente `app/src/components/ServerTab/StructuredStoriesSettingsPage.tsx`, registrado em `ServerTab.tsx` (`tabs`), `Sidebar.tsx` (`settings.subPages`) e `router.tsx`.
  - Permite definir os padrões globais de segmentação (`chunk_mode`, `min_chars`, `max_sentences`, `soft_max_chars`, `hard_max_chars`, `detect_speakers`, `respect_paragraphs`, `tail_merge`), `default_gap_ms` e padrões de voz/idioma/motor/efeito, com botão **Restaurar defaults de fábrica**.
- **Sidebar esquerda (lista de scripts):** semelhante ao `StoryList`, mostrando nome, contagem de blocos (`42/95 prontos`), duração total e botão **`+ Novo Roteiro`**.
- **Área principal direita:**
  1. **Cabeçalho fixo compacto:** título, resumo (`95 blocos · 12 renderizados · 03:48 · gap 200 ms`), botão **`Configurações desta história`** (abre `ScriptSettingsPopover` com badge **`Personalizada`** quando `use_custom_settings = true`, toggle para sobrescrever os padrões globais somente naquele roteiro e botão **Usar padrões globais** em 1 clique), botão **Colar / Re-segmentar roteiro** (abre/fecha drawer superior), **Exportar Áudio** (`WAV`, `MP3`, `M4B` com capítulos) e CTA **`Gerar pendentes (83)`** / **`Cancelar fila`**.
  2. **Drawer colapsável de importação & chunking:**
     - Textarea ampla para colar até `25.000+` caracteres (contador de caracteres e estimativa de blocos ao vivo via debounce no `preview-split`).
     - Controles em 1 linha: `Modo` (**`Determinístico (PT-BR)`** | `LLM Local`), `Mín. chars` (`160`), `Máx. frases` (`2` | **`3`**), `Alvo máx. chars` (`360`), toggle `Detectar falantes (Nome:)`, voz/motor padrão, `Substituir` vs `Adicionar ao final`.
  3. **Barra de seleção e filtro (sticky):**
     - `☐ Todos` · `X selecionados` · Dropdown **`Trocar voz`** (aplica em lote com auto-compatibilidade de motor) · `Gap padrão (ms)` · Filtros por status (`Todos`, `Rascunho`, `Na fila`, `Prontos`, `Falhou`) · Campo de busca textual.
  4. **Lista de blocos compactos (`ScriptBlockRow.tsx` — ~`56 px` recolhido vs `~140 px` do `StoryChatItem`):**
     ```
     [≡] [☐] [#01] [Avatar 28px clicável] [Brender · OmniVoice]  "Esse parque dá armas reais pros visitantes. Você entra..."   [● Pronto · 3.8s] [▶] [↻] [⋯]
     ```
     - **Clique no avatar (`28px`):** abre `VoiceAvatarPicker` (popover com busca + filtro por tipo) para trocar a voz só daquele balão em 1 clique.
     - **Clique no texto:** expande inline para `<Textarea>` editável (com atalho `Ctrl+Enter` para salvar e `Ctrl+Shift+Enter` para salvar e re-gerar no slot).
     - **Menu `⋯`:** *Dividir no meio*, *Mesclar com o próximo*, *Definir pausa após este bloco (ms)*, *Abrir histórico de versões (takes)*, *Excluir bloco*.
     - **Erro isolado (`failed`):** badge vermelho compacto + tooltip com causa + botão de retry direto na linha.
  5. **Timeline inferior reaproveitada (`StoryTrackEditor`):** exibida automaticamente assim que existir `>= 1` bloco renderizado, mantendo o controle visual da sequência, waveform, zoom, trim e navegação por playhead — incluindo botão compacto de **velocidade de reprodução (`1x / 1.5x / 1.75x / 2x / 3x / 0.5x`)** no mesmo padrão visual do player principal.

---

## 5. Fases de Execução e Portões

### Fase 1 — Modelo de Dados + Chunker Determinístico PT-BR (+ LLM opcional) no `m8-voicebox`
**Arquivos:** `m8_satellite/structured_stories/__init__.py`, `db.py`, `chunker.py`, `schemas.py`, `m8_satellite/tests/test_structured_stories_chunker.py`.

- [x] **1.1 Tabelas aditivas:** criar `structured_story_settings` (singleton `id = 1`), `structured_scripts` (com `use_custom_settings` e `default_effects_preset_id`) e `structured_script_blocks` + índices de forma idempotente no startup (`m8_satellite/app.py`), mantendo `stories`/`story_items`/`generations` sem `ALTER TABLE`.
- [x] **1.2 Chunker determinístico PT-BR (`chunker.py`):**
  - Tokenizador de frases com proteção de abreviações PT-BR/EN, decimais, siglas e `[tags]`.
  - Gate `min_chars=160` + `max_sentences=3` + `soft_max_chars=360` + `hard_max_chars=750` (fallback cláusula → espaço, nunca cortando frase normal nem palavra).
  - Detecção opcional de falantes (`Nome: fala`) + *tail-merge* anti-bloco órfão.
- [x] **1.3 Modo opcional LLM local janelado:** janelas de `~1.500 chars`, validação de preservação textual (fallback determinístico automático se divergir) e `unload_llm_model()` ao finalizar.
- [x] **1.4 Portão Fase 1:** testes unitários verdes cobrindo roteiro sintético de `25.000+` caracteres (100% preservação lexical, zero frases cortadas no meio, abreviações PT-BR preservadas, frases curtas respeitando `min_chars`, frases longas respeitando `soft_max_chars`, detecção de falantes e fallback LLM).

---

### Fase 2 — Fila Server-Side, Auto-Ripple & Re-geração no Slot (`m8-voicebox`)
**Arquivos:** `m8_satellite/structured_stories/service.py`, `routes.py`, integração mínima em `backend/services/stories.py` (apenas ocultar `backing_story_id` em `list_stories()`), `m8_satellite/app.py` (registrar router `/scripts` + recuperação de blocos ativos em startup), `m8_satellite/tests/test_structured_stories_service.py`.

- [x] **2.1 Configurações globais/personalizadas, CRUD + preview + edição em lote:** implementar `GET / PUT /scripts/settings`, helper `resolve_effective_script_settings(script, global_settings)` (com auto-ripple automático ao alterar `default_gap_ms` via `PATCH /scripts/{script_id}` e fallback limpo ao restaurar padrões globais) e todas as rotas `/scripts/*` da Seção 3.2, com auto-resolução de `engine`/`model_size` compatível ao trocar `profile_id` (ex.: perfil *preset* Kokoro vs *cloned* OmniVoice vs *designed*).
- [x] **2.2 `recalculate_script_timeline(script_id)` (Auto-Ripple):** recálculo transacional de `start_time_ms` respeitando `position`, `effective_ms` (com `trim`) e `pause_after_ms ?? default_gap_ms`.
- [x] **2.3 Orquestração server-side em `task_queue.py`:**
  - `render_blocks()` cria `Generation`s e enfileira em ordem com callback server-side que insere/atualiza o `StoryItem` no slot correto e chama `recalculate_script_timeline()`.
  - Propaga status `queued` → `waiting_gpu` → `generating` → `rendered`/`failed`/`cancelled` para `structured_script_blocks`, herdando 100% da blindagem do Plano 020 (`pending_gpu_calls`, heartbeat, FIFO justo e cancelamento sem lease fantasma).
  - Protege blocos renderizados e pendentes contra GC do `IdleReaper`.
- [x] **2.4 `regenerate_block()` no slot:** aceita override de `text`, `profile_id`, `engine`, `model_size`, `instruct`, `seed`, `effects_preset_id`, cria nova `Generation` vinculada ao mesmo `story_item_id` (preservando a `generation` anterior no histórico), zera `trim` e executa Auto-Ripple imediato.
- [x] **2.5 Recovery no startup:** blocos deixados em `queued`/`waiting_gpu`/`generating` após restart do container são marcados de forma limpa (`failed` com nota de reinício) prontos para retry.
- [x] **2.6 Portão Fase 2:** testes de integração verdes validando:
  - Lote de 5 blocos renderizado em ordem sem depender de SSE;
  - Auto-ripple exato ao substituir bloco `#2` com áudio maior (`3.0s → 4.0s`: `#3..#5` deslocam `+1.000 ms`) e menor (`4.0s → 2.2s`: `#3..#5` recuam `-1.800 ms`);
  - Falha isolada no bloco `#3` não interrompe `#4` e `#5` + retry recupera `#3` no slot;
  - Cancelamento durante `waiting_gpu` deixa `0` leases fantasmas.

---

### Fase 3 — Novo Menu Lateral `História Estruturada` (`/scripts`) & UI de Alta Densidade (`m8-voicebox`)
**Arquivos:** `app/src/components/Sidebar.tsx`, `app/src/router.tsx`, `app/src/components/AppFrame/AppFrame.tsx`, `app/src/components/ServerTab/ServerTab.tsx`, `app/src/components/ServerTab/StructuredStoriesSettingsPage.tsx`, `app/src/stores/structuredStoryStore.ts`, `app/src/lib/hooks/useStructuredStories.ts`, `app/src/lib/hooks/useStoryPlayback.ts` (preload em lotes de 6), `app/src/components/StructuredStoriesTab/*` (`StructuredStoriesTab.tsx`, `ScriptList.tsx`, `ScriptEditor.tsx`, `ScriptSettingsPopover.tsx`, `ScriptSplitDrawer.tsx`, `ScriptBlockRow.tsx`, `VoiceAvatarPicker.tsx`), `app/src/i18n/locales/pt-BR/translation.json`, `app/src/i18n/locales/en/translation.json`.

- [x] **3.1 Rota, menu lateral & subpágina de Configurações:** adicionar item **`História Estruturada`** (`/scripts`, ícone `ScrollText`) logo abaixo de `Histórias` na `Sidebar.tsx` + `router.tsx`, e adicionar a aba **`Histórias Estruturadas`** (`/settings/structured-stories`, `StructuredStoriesSettingsPage.tsx`) em `ServerTab.tsx` + `Sidebar.tsx` (`settings.subPages`) + `router.tsx`. Em `AppFrame.tsx`, exibir `StoryTrackEditor` ligado ao `backing_story_id` quando houver `>= 1` item renderizado.
- [x] **3.2 Componentes compactos de alta densidade & configurações por história:** implementar `ScriptSettingsPopover.tsx` (sobrescrita personalizada com badge `Personalizada` e reset para padrões globais), drawer colapsável de colagem/preview-split, barra sticky de seleção/filtro/ações em lote, `ScriptBlockRow` (~`56 px` fechado, expansão inline ao editar) e `VoiceAvatarPicker` (popover de troca rápida clicando no avatar).
- [x] **3.3 Polling leve + preload limitado:** polling único `2s` apenas enquanto houver blocos ativos; preload do `useStoryPlayback.ts` limitado a **máx. `6` fetches concorrentes** (suportando 100+ clipes sem saturar conexões).
- [x] **3.4 Velocidade na revisão (timeline):** adicionar botão compacto de velocidade (`1x / 1.5x / 1.75x / 2x / 3x / 0.5x`) no `StoryTrackEditor` para facilitar revisão rápida de roteiros longos (opcionalmente parametrizando `playbackRate` no `AudioBufferSourceNode`).
- [x] **3.5 Portão Fase 3:** `bunx --bun vite build` (`Dockerfile.cuda` Stage `frontend`) limpo com `0` erros de TypeScript/bundle + rota `/stories` tradicional preservada intacta.

---

### Fase 4 — Paridade REST + Tool MCP `m8_voice_scripts` (`media8-engine 1.13.0`)
**Arquivos:** `src/media8_engine/voicebox_client.py`, `voicebox_service.py`, `voicebox_api.py`, `voicebox_mcp.py`, `__init__.py` (`1.13.0`), `docs/api-and-mcp.md`, `tests/test_voicebox_scripts.py`.

- [x] **4.1 Proxy REST `/v1/voice/scripts/*`:** espelhar todos os endpoints da Seção 3.2, incluindo `GET / PUT /v1/voice/scripts/settings` (com `async_job=true` + `request_id` idempotente em `render`, `regenerate` e `export` para projetos HOT via Portaria de Mídia).
- [x] **4.2 Tool MCP dedicada `m8_voice_scripts`:** expor todas as ações (`get_settings`, `update_settings`, `list`, `create`, `get`, `update`, `delete`, `preview_split`, `split`, `update_block`, `bulk_update`, `split_block`, `merge_blocks`, `reorder`, `delete_block`, `render`, `cancel`, `regenerate_block`, `export`) com validação de argumentos e mensagens claras.
- [x] **4.3 Portão Fase 4:** suíte completa `pytest` na `media8-engine` 100% verde (incluindo novos testes de contrato `test_voicebox_scripts.py` + validação da contagem total de tools MCP).

---

### Fase 5 — Cutover Seguro e Validação E2E em Produção (RTX 5070)
- [x] **5.1 Janela de ociosidade confirmada:** duas leituras seguidas (`10s`) em `GET http://localhost:8780/v1/scheduler` com `active == []`, `waiting == 0` e `0` jobs ativos.
- [x] **5.2 Backup e tags de rollback:** backup de `.env` e SQLite (`m8-voicebox` + `media8-engine`) em `C:\Users\Havenox\backups\media8\plano-026-<timestamp>` + tags `m8-voicebox:rollback-pre-plano026` e `m8-media8-engine:rollback-pre-plano026`.
- [x] **5.3 Cutover ordenado:**
  - `m8-voicebox 0.3.0`: `git pull --ff-only`, `docker compose up -d --build`, validar `/health` (`0.3.0`, `healthy`) e `docker exec m8-voicebox pytest -v m8_satellite/tests`.
  - `media8-engine 1.13.0`: `git pull --ff-only`, `docker compose up -d --no-deps --force-recreate media8-engine`, validar `/health` (`1.13.0`, satélites `ok`) e `docker exec media8-engine pytest -q`.
- [x] **5.4 Ensaio E2E ao vivo na RTX 5070:**
  1. Enviar roteiro de teste com `25.000` chars para `/v1/voice/scripts/preview-split` → confirmar `0` frases cortadas no meio, `100%` preservação lexical, abreviações PT-BR intactas e distribuição equilibrada de blocos (`min_chars` / `2–3` frases).
  2. Criar script com 4 blocos curtos de 2 vozes diferentes (1 troca individual + 1 troca em lote), disparar `render` via `m8_voice_scripts`, confirmar ordem exata e `start_time_ms` contíguo (`gap = 200 ms`).
  3. Re-gerar bloco `#2` com texto mais longo (e voz trocada) via `regenerate_block` → confirmar substituição no slot `#2` e **Auto-Ripple exato** nos `start_time_ms` de `#3` e `#4` (sem overlap nem buraco!).
  4. Exportar WAV/MP3 da timeline final e validar duração real via `ffprobe`.
  5. Purgar o script e gerações de teste e confirmar VRAM livre restaurada e scheduler ocioso.

---

### Fase 6 — Fechamento Documental (e extensão opcional da CLI)
- [x] **6.1** Marcar todos os itens `[x]` neste plano, criar o estudo de caso canônico em `docs/implementations/plano-026-m8-voicebox-historia-estruturada.md`, atualizar `docs/README.md`, `docs/implementations/README.md`, `docs/backlog.md`, `m8-voicebox/docs/BACKLOG.md`, `Havenox-PC/servicos/m8-voicebox.md` e `Havenox-PC/docs/logs/action-log.md`.
- [ ] **6.2 (Opcional / pós-cutover)** Avaliar adição de subcomando `m8.py voice script ...` no cliente `media8-engine-client` respeitando SemVer (`min_server_version`).

---

## 6. Critérios de Aceite

- [x] A tela tradicional **Histórias** (`/stories`) permanece 100% preservada e limpa (sem `backing_story_id` de scripts estruturados aparecendo nela).
- [x] Todos os parâmetros de chunking (`chunk_mode`, `min_chars`, `max_sentences`, `soft_max_chars`, `hard_max_chars`, `detect_speakers`, `respect_paragraphs`, `tail_merge`), `default_gap_ms` e padrões de voz/idioma/motor/efeito são configuráveis globalmente em **`Configurações → Histórias Estruturadas`** (`/settings/structured-stories`) e podem ser sobrescritos por história (`use_custom_settings`) com reset em 1 clique e auto-ripple ao alterar `default_gap_ms`.
- [x] Novo menu lateral **`História Estruturada`** (`/scripts`) aceita roteiros de `25.000+` caracteres com lista compacta fluida e timeline inferior reaproveitada.
- [x] Chunker determinístico PT-BR nunca corta frase no meio, respeita o gate `min_chars` (acumulando além de 3 frases quando muito curtas) e `soft_max_chars` (2 frases quando médias), preserva abreviações PT-BR e 100% do texto.
- [x] Troca de voz funciona tanto clicando no avatar de um bloco quanto em lote (seleção múltipla), com compatibilidade automática de motor.
- [x] Geração roda 100% no servidor (zero tempestade de SSEs), respeita FIFO justo com o `hf-renderer` e mantém blocos persistidos mesmo recarregando o navegador.
- [x] Re-gerar um bloco com novo texto/voz/seed substitui o áudio no mesmo slot e executa **Auto-Ripple** automático em todos os blocos seguintes com `gap` padrão configurável.
- [x] Paridade completa exposta em `media8-engine 1.13.0` via `/v1/voice/scripts/*` e tool MCP `m8_voice_scripts`.
- [x] Zero impacto em projetos reais (`D:\M8StudioData`), gerações existentes e demais satélites.
