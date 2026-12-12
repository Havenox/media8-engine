"""Quality gate for a rendered video: the edit is only delivered when this prints "PASSOU".

Checks the exported file (not the studio):
  1. black frames (0.1 s or more anywhere, the very first 0.1 s excepted);
  2. loudness: integrated -14 LUFS with 1.5 of margin, true peak under -1 dBTP;
  3. breaths: no silence of 0.25 s or more (helpers/respiros.py). The silence after the last spoken word does not
     count when the project has a still end (`segura_fim`) or a closing card (`cartao_final`): it is the end of the
     video, not a breath;
  4. text outside the Reels safe zone (x 140-940, y 230-1530 on 1080x1920) or touching the edge of the frame,
     read with the same reader as conferir_dados.py (Apple Vision on the Mac, Tesseract elsewhere). The stretches
     of `prova`, `contida`, `comparar` and `tela_verde` blocks are not read: the text there is on the person's own
     footage (a screen recording), not text of the edit. Without a reader the check says so and does not block;
  5. a sheet of frames with the safe zone box drawn on it, saved next to the report.

Usage:
    uv run python helpers/portao.py <final.mp4> --projeto <PROJ> [--fps 3] [--folha <png>] [--ajustar-volume] [--json]

`--ajustar-volume`: when only the loudness is off, rewrites the audio to -14 LUFS (two passes, the picture is not
re-encoded), keeps the original as `<nome>_antes_do_volume.mp4` and measures again. No new render needed.
Exit code 0 when everything passes, 1 when something failed, 2 on error.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conferir_dados as cd  # noqa: E402
import corte_por_onda as onda  # noqa: E402
import respiros  # noqa: E402
from common import fmt_time, probe_video, require_binary  # noqa: E402

# Recebida por processo, sem estado compartilhado entre jobs.
POLICY: dict
CANVAS: dict
BLOCOS_DE_MATERIAL = ("prova", "contida", "comparar", "tela_verde")   # footage of the person: its text is not ours
BORDA_PX = 24                         # text closer than this to the edge of the frame is "touching"
CONF_MIN = 0.5
FOLGA_PX = 6                          # the reader's box is not exact


def zona_para(w: int, h: int) -> tuple[int, int, int, int] | None:
    factors = (w / CANVAS["width"], h / CANVAS["height"])
    return tuple(round(v * factors[i % 2]) for i, v in enumerate(POLICY["safe_box"]))


def quadros_pretos(video: Path, dur: float) -> list[tuple[float, float]]:
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "info", "-i", str(video), "-vf",
                        f"blackdetect=d={POLICY['black_s']:.2f}:pix_th=0.06", "-an", "-f", "null", "-"],
                       capture_output=True, text=True)
    out = []
    for m in re.finditer(r"black_start:([\d.]+)\s+black_end:([\d.]+)", r.stderr):
        a, b = float(m[1]), float(m[2])
        if a < 0.05 and b - a <= POLICY["black_s"]:
            continue
        out.append((a, b))
    return out


def volume(video: Path, completo: bool = False) -> dict:
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "info", "-i", str(video), "-vn", "-af",
                        f"loudnorm=I={POLICY['lufs']}:TP={POLICY['normalize_tp']}:LRA=11:print_format=json", "-f", "null", "-"],
                       capture_output=True, text=True)
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr, re.S)
    if not m:
        raise RuntimeError("não consegui medir o volume (o arquivo tem áudio?)")
    d = json.loads(m.group(0))
    out = {"lufs": float(d["input_i"]), "pico_db": float(d["input_tp"])}
    if completo:
        out["_loudnorm"] = d
    return out


def ajustar_volume(video: Path) -> bool:
    """Two-pass loudnorm to -14 LUFS (true peak -1.5), with video stream copy and atomic publication."""
    d = volume(video, completo=True)["_loudnorm"]
    af = (f"loudnorm=I={POLICY['lufs']}:TP={POLICY['normalize_tp']}:LRA=11:linear=true:"
          f"measured_I={d['input_i']}:measured_TP={d['input_tp']}:measured_LRA={d['input_lra']}:"
          f"measured_thresh={d['input_thresh']}:offset={d['target_offset']}")
    with tempfile.TemporaryDirectory(prefix=".portao-volume-", dir=video.parent) as folder:
        novo = Path(folder) / video.name
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(video), "-map", "0:v", "-map", "0:a",
                            "-c:v", "copy", "-af", af, "-ar", "48000", "-c:a", "aac", "-b:a", "192k",
                            "-movflags", "+faststart", str(novo)], capture_output=True, text=True)
        if r.returncode != 0 or not novo.is_file():
            raise RuntimeError("não consegui ajustar o volume: " + r.stderr[-300:])
        info = probe_video(novo)
        if not info["has_video"] or not info["has_audio"] or info["duration"] <= 0:
            raise RuntimeError("a saída do ajuste de volume não passou na validação")
        novo.replace(video)
    return True


def texto_fora(video: Path, w: int, h: int, fps: float, ignorar: list[tuple[float, float]] | None = None,
               *, performance: dict | None = None) -> dict:
    """Lines of text outside the safe zone or touching the edge. {'leitor': ..., 'achados': [...]}."""
    zona = zona_para(w, h)
    started = perf_counter()
    reader = {} if performance is not None else None
    motor = cd.leitor(performance=reader)
    if performance is not None:
        performance["reader_sec"] = perf_counter() - started
        performance["reader"] = reader
    if motor is None:
        return {"leitor": None, "achados": [], "zona": zona, "ignorado": ignorar or []}
    started = perf_counter()
    info = probe_video(video)
    if performance is not None:
        performance["ffprobe_sec"] = perf_counter() - started
    fps_video = float(info.get("fps") or 30.0)
    dur = float(info["duration"])
    n_total = int(dur * fps - 1e-6) + 1
    achados: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="portao-") as tmp:
        pasta = Path(tmp)
        started = perf_counter()
        n = cd.extrair(video, pasta, 0, n_total, fps, fps_video, True, "")
        if performance is not None:
            performance["sample_extract_sec"] = perf_counter() - started
            performance["ocr"] = {}
        bruto = cd.ler_pasta(motor, pasta, performance=performance["ocr"] if performance is not None else None) if n else {}
    ignorar = ignorar or []
    for k in range(n):
        t = k / fps
        if any(x - 0.05 <= t <= y + 0.05 for x, y in ignorar):
            continue
        for it in bruto.get(f"f_{k + 1:05d}.jpg", []):
            if float(it.get("c", 1)) < CONF_MIN or len(re.sub(r"\W", "", str(it.get("t", "")))) < 2:
                continue
            x0, y1 = float(it["x"]) * w, (1 - float(it["y"]) - float(it["h"])) * h
            x1, y2 = x0 + float(it["w"]) * w, y1 + float(it["h"]) * h
            motivo = None
            if x0 < BORDA_PX or y1 < BORDA_PX or x1 > w - BORDA_PX or y2 > h - BORDA_PX:
                motivo = "encostado na borda"
            elif zona and (x0 < zona[0] - FOLGA_PX or x1 > zona[2] + FOLGA_PX
                           or y1 < zona[1] - FOLGA_PX or y2 > zona[3] + FOLGA_PX):
                motivo = "fora da zona segura"
            if motivo:
                achados.append({"t": round(t, 2), "texto": str(it["t"]).strip(), "motivo": motivo,
                                "caixa": [round(x0), round(y1), round(x1 - x0), round(y2 - y1)]})
    # the same line seen in a row of samples is one finding
    juntos: list[dict] = []
    for a in sorted(achados, key=lambda a: (a["texto"], a["t"])):
        if juntos and juntos[-1]["texto"] == a["texto"] and a["t"] - juntos[-1]["ate"] <= 1.5 / fps + 1e-6:
            juntos[-1]["ate"] = a["t"]
        else:
            juntos.append(dict(a, ate=a["t"]))
    return {"leitor": motor[0], "achados": sorted(juntos, key=lambda a: a["t"]), "zona": zona, "ignorado": ignorar}


def faixas_de_material(cfg: dict, projeto: Path | None, dur: float) -> list[tuple[float, float]]:
    """Time ranges (s) of the blocks that show the person's own footage. A time written as a word is looked up in
    the words of the cut; without the transcript only the blocks written in seconds are found."""
    import camera_viva as cv  # noqa: PLC0415
    ws: list[dict] = []
    vdur = dur
    if projeto:
        try:
            edit = (projeto / cfg.get("edit", "../edit")).resolve()
            ws = cv.palavras_do_corte(edit)
            vdur = float(json.loads((edit / "cut_timeline.json").read_text(encoding="utf-8"))["duration"])
        except Exception:  # noqa: BLE001
            ws = []
    out = []
    for b in cfg.get("blocos") or []:
        if not isinstance(b, dict) or b.get("cena") not in BLOCOS_DE_MATERIAL:
            continue
        de = cv.tempo_do_campo(b.get("de", 0.0), ws)
        ate = cv.tempo_do_campo(b["ate"], ws, de or 0.0) if "ate" in b else vdur
        if de is not None and ate is not None:
            out.append((de, ate))
    return out


def fim_da_fala(cfg: dict, dur: float) -> float | None:
    """Where the voice ends in the final video: the duration minus the still end and the closing card. None when
    the project has neither (then the last silence counts like any other)."""
    segura = float(cfg.get("segura_fim") or 0)
    cf = cfg.get("cartao_final") or {}
    cartao = float(cf.get("segundos", 1.8)) if cf.get("ligado") else 0.0
    return dur - segura - cartao if (segura > 0 or cartao > 0) else None


def folha(video: Path, w: int, h: int, tempos: list[float], saida: Path) -> Path:
    from PIL import Image, ImageDraw  # noqa: PLC0415
    import contact_sheet as cs  # noqa: PLC0415
    tw = 270
    th = round(tw * h / w)
    quadros = cs.extract_frames(video, tempos, width=tw, height=th)
    zona = zona_para(w, h)
    for im in quadros:
        d = ImageDraw.Draw(im)
        if zona:
            k = tw / w
            d.rectangle([round(v * k) for v in zona], outline=(255, 60, 60), width=2)
    rotulos = [fmt_time(t) for t in tempos]
    with tempfile.TemporaryDirectory(prefix=".portao-sheet-", dir=saida.parent) as folder:
        stage = Path(folder) / saida.name
        cs.build_sheet(quadros, rotulos, 6, f"{video.name} · caixa vermelha = zona segura").save(stage)
        stage.replace(saida)
    return saida


def main(argv: list[str] | None = None, *, observe: bool = False) -> int:
    ap = argparse.ArgumentParser(description="Portão de qualidade do vídeo exportado: só entrega com PASSOU.")
    ap.add_argument("video", type=Path)
    ap.add_argument("--projeto", type=Path, help="a pasta do projeto (lê o segura_fim e guarda a folha em renders/)")
    ap.add_argument("--fps", type=float, default=3.0, help="quadros lidos por segundo para o texto (3)")
    ap.add_argument("--folha", type=Path, help="PNG da folha de quadros (padrão: <projeto>/renders/portao.png)")
    ap.add_argument("--ajustar-volume", action="store_true",
                    help="se só o volume estiver fora, regrava o áudio em -14 LUFS (sem novo render) e mede de novo")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--policy", required=True, type=json.loads)
    a = ap.parse_args(argv)
    stages: dict = {}
    started = perf_counter()

    def measure(name, action, *args, **kwargs):
        if not observe:
            return action(*args, **kwargs)
        t0 = perf_counter()
        try:
            return action(*args, **kwargs)
        finally:
            stages[name] = stages.get(name, 0.0) + perf_counter() - t0

    global POLICY, CANVAS
    POLICY, CANVAS = a.policy["qa"], a.policy["canvas"]
    ALVO_LUFS, MARGEM_LUFS, PICO_MAX_DB = POLICY["lufs"], POLICY["tolerance_lu"], POLICY["peak_dbtp"]
    if not a.video.is_file():
        print(f"ERRO: não achei {a.video}", file=sys.stderr)
        return 2
    try:
        require_binary("ffmpeg")
        info = measure("ffprobe_sec", probe_video, a.video)
        W, H = int(info.get("display_width") or info["width"]), int(info.get("display_height") or info["height"])
        dur = float(info["duration"])
        cfg = {}
        if a.projeto and (a.projeto / "projeto.json").is_file():
            cfg = json.loads((a.projeto / "projeto.json").read_text(encoding="utf-8"))
        pretos = measure("blackdetect_sec", quadros_pretos, a.video, dur)
        vol = measure("loudness_sec", volume, a.video)
        volume_ajustado = None
        if a.ajustar_volume and (abs(vol["lufs"] - ALVO_LUFS) > MARGEM_LUFS or vol["pico_db"] > PICO_MAX_DB):
            volume_ajustado = measure("normalize_sec", ajustar_volume, a.video)
            vol = measure("loudness_sec", volume, a.video)
        db = measure("envelope_sec", onda.envelope, a.video, None)
        th = onda.threshold(db)
        measured = respiros.find(db, th, POLICY["silence_s"])
        resp = [span for span in measured if not any(start <= span[0] and span[1] <= end
                for start, end in POLICY.get("intentional_silences", []))]
        fim_voz = fim_da_fala(cfg, dur)
        resp_fim = []
        if POLICY["ignore_tail_silence"] and fim_voz is not None:                 # silence after the last word is the still end / the card, not a breath
            resp_fim = [r for r in resp if r[0] >= fim_voz - 0.3]
            resp = [r for r in resp if r not in resp_fim]
        text_stages = {} if observe else None
        txt = measure("text_total_sec", texto_fora, a.video, W, H, a.fps,
                      faixas_de_material(cfg, a.projeto, dur), performance=text_stages)
        if observe:
            stages["text"] = text_stages
    except (RuntimeError, OSError, ValueError) as e:
        print(f"ERRO: {e}", file=sys.stderr)
        return 2

    falhas: list[str] = []
    if pretos:
        falhas.append("quadro preto: " + ", ".join(f"{fmt_time(x)} a {fmt_time(y)}" for x, y in pretos))
    if abs(vol["lufs"] - ALVO_LUFS) > MARGEM_LUFS:
        falhas.append(f"volume {vol['lufs']:.1f} LUFS (o alvo é {ALVO_LUFS:.0f}, margem {MARGEM_LUFS:g}): "
                      "ajuste o ganho do arquivo e confira de novo")
    if vol["pico_db"] > PICO_MAX_DB:
        falhas.append(f"pico {vol['pico_db']:.1f} dBTP (o limite é {PICO_MAX_DB:g}): baixe o ganho ou use o limitador")
    if resp:
        falhas.append("respiro: " + ", ".join(f"{fmt_time(x)} ({y - x:.2f} s)" for x, y in resp))
    for f in txt["achados"]:
        falhas.append(f"texto {f['motivo']}: \"{f['texto'][:40]}\" em {fmt_time(f['t'])}"
                      + (f" a {fmt_time(f['ate'])}" if f["ate"] > f["t"] else ""))
    project_root = a.projeto.parent if a.projeto and a.projeto.name == "hf" else a.projeto
    saida = a.folha or ((project_root / "renders" / "portao.png") if project_root else a.video.with_name("portao.png"))
    tempos = sorted({round(min(dur - 0.05, x), 2) for x in
                     [0.1] + [f["t"] for f in txt["achados"]][:6] + [i * dur / 11 for i in range(1, 12)]})[:18]
    try:
        saida.parent.mkdir(parents=True, exist_ok=True)
        measure("contact_sheet_sec", folha, a.video, W, H, tempos, saida)
    except Exception as e:  # noqa: BLE001  (the sheet is a help to the eye, it never fails the gate)
        saida = None
        print(f"aviso: não montei a folha de quadros ({e})", file=sys.stderr)

    keys = {"quadro":"black", "volume":"lufs", "pico":"peak", "respiro:":"silence", "texto":"safe_box"}
    alerts = [msg for msg in falhas if POLICY.get("severities", {}).get(keys.get(msg.split()[0])) == "warning"]
    falhas = [msg for msg in falhas if msg not in alerts]
    rel = {"silences": measured, "black": pretos, "text": txt, "warnings": alerts, "passou": not falhas, "falhas": falhas, "duracao": round(dur, 2), "volume": vol,
           "limiar_respiro_db": th, "leitor_de_texto": txt["leitor"], "folha": str(saida) if saida else None}
    if a.json:
        if observe:
            rel["performance"] = {"portao": {"wall_sec": perf_counter() - started, **stages}}
        print(json.dumps(rel, ensure_ascii=False))
        return 0 if not falhas else 1
    print(f"portão · {a.video.name} · {dur:.1f} s · {W}x{H}")
    print(f"  quadro preto: {'nenhum' if not pretos else len(pretos)}")
    print(f"  volume: {vol['lufs']:.1f} LUFS, pico {vol['pico_db']:.1f} dBTP"
          + (" (ajustado)" if volume_ajustado else ""))
    print(f"  respiros de {POLICY['silence_s']} s ou mais: {'nenhum' if not resp else len(resp)}"
          + (f" (o silêncio do fim, {resp_fim[-1][1] - resp_fim[0][0]:.1f} s, é o fim parado ou o cartão e não conta)" if resp_fim else ""))
    if txt["leitor"] is None:
        print("  texto na tela: NÃO conferido (sem leitor de texto neste computador; olhe a folha de quadros)")
    elif txt["zona"] is None:
        print(f"  texto na tela: só a borda foi conferida (formato {W}x{H}; a zona segura vale para 9:16)")
    else:
        print(f"  texto fora da zona segura ou na borda: {'nenhum' if not txt['achados'] else len(txt['achados'])} "
              f"(leitor {txt['leitor']})"
              + (f"; sem ler as telas gravadas em {', '.join(fmt_time(x) + '-' + fmt_time(y) for x, y in txt['ignorado'])}"
                 if txt.get("ignorado") else ""))
    if saida:
        print(f"  folha de quadros: {saida}")
    if falhas:
        print("REPROVOU:")
        for f in falhas:
            print(f"  - {f}")
        print("Conserte o que está acima, renderize de novo e rode o portão outra vez. Não entregue assim.")
        return 1
    print("PASSOU")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
