# Contrato de Rig 2.5D (`rig.json`)

| Campo | Descrição | Default |
| :--- | :--- | :--- |
| `selectors.head` | Grupo/elemento da cabeça | `#head` |
| `selectors.torso` | Grupo/elemento do tronco | `#torso` |
| `selectors.pupil` | Pupila/íris para tracking ocular | `#pupil` |
| `selectors.eyelids` | Pálpebras para piscadas determinísticas | `["#eyelid-top", "#eyelid-bottom"]` |
| `selectors.mouth` | Boca para lip-sync (`scaleY`) | `#mouth` |
| `selectors.arm` | Braço articulado | `#arm` |
| `selectors.wand` | Varinha (`line` ou grupo com pivô) | `#wand` |
| `wand.pivot` | Pivô `[x, y]` em coordenadas do viewBox | `[180, 260]` |
| `wand.length_px` | Comprimento fixo em pixels da composição | `240` |
| `wand.fixed_length` | Mantém comprimento constante | `true` |
| `wand.direction_only` | Aponta direção sem esticar até o alvo | `true` |
