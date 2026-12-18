---
name: character-presenter-25d
description: Renderiza e anima deterministicamente personagens vetoriais 2.5D articulados da Asset Library com lip-sync por voice-envelope e varinha curta de comprimento fixo.
---

# Character Presenter 2.5D

## Quando ativar

- Quando a produção pedir um apresentador/narrador 2.5D reutilizável (ex.: `popcine_ciclope`) ou usar um `Overlay Profile` que referencia `character-presenter-25d@1.0.0`.
- O personagem deve ser um ativo de dados puros publicado na `Asset Library` (`type: "character_25d"`), contendo um SVG articulado e opcionalmente `rig.json`.

## Regras operacionais

1. Toda animação deriva exclusivamente de `(localSeconds, globalFrame, envelope, events)` — zero estado mutável entre frames.
2. A varinha mantém comprimento fixo (`wand_length_px`, `wand_fixed_length: true`, `wand_direction_only: true`), rotacionando apenas o ângulo na direção do alvo normalizado `[x, y]`.
3. O lip-sync usa exclusivamente o envelope vocal (`voice-envelope.json`) da faixa de voz isolada quando disponível.
4. O apresentador respeita `hide_on_final_card` para sair limpo antes do cartão final.
