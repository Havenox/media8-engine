# Plano 015B.1 · Portaria de áudio e higiene de WAV

A engine 1.6.1 escolhe o formato pelo papel na entrada. O cliente 1.3.1 documenta a escolha e exige engine 1.6.0 ou posterior. As receitas usam o `stored_path` devolvido no recibo. O preflight continua consultando o SHA-256 do arquivo original. [Contrato REST e MCP](../api-and-mcp.md#preflight-e-recibo-de-mídia)

| Papel | Política `role_based` |
| --- | --- |
| `asset` | Ogg Opus a 48 kHz, com alvo de 96 kb/s mono ou 128 kb/s nos demais casos. Ogg Opus de 48 kHz já conforme passa byte a byte. A extensão da saída nova é `.ogg`. |
| `inbox` e `reference` | PCM compatível vira FLAC de 48 kHz, compressão 6. Áudio já comprimido, com ou sem perdas, passa intacto. |
| `recipe` | Conserva os bytes enviados. |

PCM cru com extensão `.pcm` é interpretado como signed 16-bit little-endian, mono, a 48 kHz. Um WAV ou AIFF informa seus parâmetros no contêiner. Para converter áudio com outra taxa, a conferência compara o PCM no domínio reamostrado de 48 kHz. A igualdade de amostras na taxa nativa aplica-se a fontes já a 48 kHz. Se a precisão da fonte não couber no FLAC de 24 bits, a engine preserva o original e marca `master_preserved`. O upload e o Studio servem `.flac` como `audio/flac` e Ogg como `audio/ogg`.

## Operação

- `MEDIA_PORTARIA_MODE=active` aplica a política. `observe` devolve `planned_action` com o original intacto. `off` e `normalize=off` mantêm a semântica de bypass.
- `MEDIA_PORTARIA_AUDIO_POLICY=role_based|opus_all|off` controla apenas a entrada de áudio. Um valor explícito tem precedência sobre `MEDIA_PORTARIA_AUDIO_OPUS_ENABLED`. Sem a política nova, o legado `true` equivale a `opus_all` com saída `.opus`. Ausência ou `false` equivale a `off`.
- Na `.env` de produção, altere a política para `off` para suspender somente a normalização de áudio ou mude o modo global para `observe` para manter o diagnóstico. Confirme `media_portaria.audio_policy` e `media_portaria.mode` em `GET /health`. A leitura vem do caminho `MEDIA_PORTARIA_ENV_FILE` e vale para novas requisições.

## Auditoria dos geradores

| Fluxo | Uso de WAV e destino |
| --- | --- |
| `wave_cutter.py` e `render_cut.py` | Mix, normalização e lista de concat ficam em scratch com limpeza no encerramento. O cache de áudio por trecho usa FLAC de 48 kHz e 24 bits nas novas execuções. Aceita o cache WAV legado quando há metadados correspondentes. |
| `denoise.py` | Sinais de autoteste, ranges e mix PCM float ficam em scratch por execução. Perfis de ruído e voz limpa reutilizáveis são publicados em FLAC de 48 kHz e 24 bits. Caches WAV antigos continuam legíveis. |
| `mixar_trilha.py` e `qa_gate.py` | Mix, stem, referências de medição e render intermediário já têm escopo temporário. O helper conserva PCM float durante o processamento. |
| `corte_por_onda.py`, `speech_regions.py`, `voz_check.py`, `edit_events.py` e `noise_check.py` | Decodificam pelo FFmpeg. A saída das etapas de medição consiste em metadados ou envelopes. A descoberta de `noise-check` inclui FLAC e WAV. |
| `api.py` e `clients.py` | Encaminham a fonte de transcrição ao WhisperX. A extração 16 kHz ocorre no job temporário do satélite e foi removida ao concluir a transcrição isolada. |
| `plano_sfx.py`, `efeitos.py` e `efeitos_gerar.py` | Os mixes de teste e a amostra para MP3 usam scratch. As exportações pedidas de SFX e a biblioteca publicada são artefatos finais. |

## Provas isoladas

| Prova | Resultado |
| --- | --- |
| 1 · Fala WAV → FLAC | 1.197.910 → 295.353 bytes, economia de 902.557 bytes (75,3%). PCM SHA-256 `a7aeb69c8bf40b98150f50537d2f57bf6213b142d4f082eb9abfb7a836f497d9` idêntico. Preflight do WAV devolveu `inbox/voice.flac`. |
| 2 · Assets Opus | WAV 1.197.910 → 168.731 bytes (85,9%). MP3 320 kb/s de 501.165 → 170.118 bytes (66,1%). Preflight confirmou reuso de ambos. Chromium reproduziu a faixa, o Studio serviu `audio/ogg` e o renderer produziu 2 s com AAC a 48 kHz. |
| 3 · Preservação e hot-reload | MP3 analítico, FLAC analítico e Ogg Opus conforme passaram byte a byte. `normalize=off`, `observe` e alteração da política para `off` preservaram o WAV no mesmo processo. |
| 4 · Higiene | `wave-cut`, `noise-check`, transcrição, denoise e mixagem processaram os fixtures. Novas execuções deixaram zero WAV em `derived/`. Três caches FLAC ocuparam 1.379.288 bytes, 7.581.352 bytes abaixo dos equivalentes PCM float de mesmo tamanho em amostras, sem contar cabeçalhos nem WAVs transitórios. Na cópia do layout legado, o editor refez o recorte com WAV em `inbox/`, mixou com WAV de `derived/` e conferiu cinco WAVs com SHA-256 intacto. |
| 5 · WARM v2 | RustFS descartável restaurou 10 arquivos com SHA-256 idênticos. Três preflights pelo SHA original reutilizaram FLAC e Ogg após retornar a HOT. |

| Consumidor | WAV | FLAC | Diferença temporal |
| --- | --- | --- | --- |
| `corte_por_onda` | 1.247 janelas | 1.247 janelas com valores idênticos | 0 ms |
| `speech_regions` | 6 regiões | As mesmas 6 regiões e pausas | 0 ms |
| `edit_events` | 59 ataques, 6 viradas, 19 picos | Os mesmos eventos nos mesmos instantes | 0 ms |
| WhisperX | 28 palavras e 4 segmentos | Texto e todos os timestamps idênticos | 0 ms |
| `mixar_trilha` | 576.512 amostras no AAC decodificado | 576.512 amostras no AAC decodificado | 0 ms medidos por correlação |

O WhisperX isolado extraiu PCM a 16 kHz de SHA-256 `25516d672df31d82aa08253b3a26ed8ded7ae4e81e7a0a4f54aab1d8313ce5b1` para ambos. O Studio entregou o FLAC com `audio/flac` e o Chromium reproduziu a faixa de aproximadamente 12,477 s.

A comparação da mixagem mediu sincronismo e contagem de amostras. As saídas AAC tiveram diferença de pico entre amostras de 0,043429 em escala normalizada. O SHA-256 idêntico refere-se ao PCM das fontes analíticas e ao PCM entregue ao WhisperX.

[Plano 015](../plans/015-dedup-hot-e-portaria-midia.md) · [Testes da política](../../tests/test_audio_portaria.py) · [Auditoria do 015B](plano-015b-portaria-de-midia.md)
