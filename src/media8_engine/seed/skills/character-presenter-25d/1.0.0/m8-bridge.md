# Integração Media8 · Character Presenter 2.5D

## Contrato de Execução Determinística

- **Offline:** todos os arquivos SVG, rig e envelope são materializados localmente em `hf/assets/` antes do render; o runtime nunca acessa rede externa.
- **HyperFrames:** a instância se acopla à timeline do HyperFrames via `seek(t)` absoluto, suportando captura fora de ordem pelos chunk-workers.
- **Seek:** `presenter.seek(localSeconds, globalFrame, endCardStartFrame)` é função pura por quadro, usando suavização simétrica `[f-1, f, f+1]` no envelope vocal.
- **Locked:** cenas marcadas como `locked` e instâncias travadas preservam suas revisões congeladas sem sobrescrita pelo compilador.
- **GPU-Lock:** o perfil declarado é `dom-2d`, sem exigir reserva extra de `webgl-heavy` no `gpu-lock`, mantendo compatibilidade total com o scheduler do renderer.
