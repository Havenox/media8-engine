"""Templates HTML/GSAP padrão Corte 1 e Corte 6 em zona segura para o scene-builder."""

from __future__ import annotations

import re
from html import escape
from typing import Any

_SHARED_FONTS_CSS = """
    @font-face { font-family: 'PoppinsBold'; src: url('assets/fontes/Poppins-Bold.ttf') format('truetype'); font-weight: 700; font-style: normal; }
    @font-face { font-family: 'TimesBoldItalic'; src: url('assets/fontes/TimesBoldItalic.ttf') format('truetype'); font-weight: 700; font-style: italic; }
    @font-face { font-family: 'OpenSauceOne'; src: url('assets/fontes/OpenSauceOne-Regular.ttf') format('truetype'); font-weight: 400; font-style: normal; }
    @font-face { font-family: 'OpenSauceOne'; src: url('assets/fontes/OpenSauceOne-Bold.ttf') format('truetype'); font-weight: 700; font-style: normal; }
    @font-face { font-family: 'Montserrat'; src: url('assets/fontes/Montserrat.ttf') format('truetype'); font-weight: 100 900; font-style: normal; }
    @font-face { font-family: 'Caveat'; src: url('assets/fontes/Caveat.ttf') format('truetype'); font-weight: 400 700; font-style: normal; }
"""


def _transition(kit, name):
    timing = kit["engine_params"].get("timing", {})
    return timing.get("transitions", {}).get(name, 0)


def _base_css(kit: dict[str, Any], *, headline_top_px: int = 240, headline_font_px: int = 76) -> str:
    colors = kit["colors"]
    params = kit["engine_params"]
    split = params.get("split", {})
    identity = params["identity"]
    accent = colors["accent"]
    accent_sec = colors.get("accent_secondary", accent)
    warn = colors.get("warn", accent)
    cap_txt = colors["caption_text"]
    bg_paper = colors["bg_paper"]
    ink = colors["ink"]
    scrim = colors.get("scrim_rgba", "transparent")
    grade_filter = params.get("grade", {}).get("quote_filter", "none")
    mask = "none"
    if split.get("enabled"):
        a, b, c = split["feather"]
        mask = f"linear-gradient(to bottom, #000 0%, #000 {a:.0%}, rgba(0,0,0,0.74) {b:.0%}, transparent {c:.0%})"
    return f"""{_SHARED_FONTS_CSS}
    #root {{ width: {kit["width"]}px; height: {kit["height"]}px; position: relative; overflow: hidden; font-family: '{kit["engine_params"]["identity"]["font"]}', sans-serif; }}
    .split-top {{
      position: absolute; left: 0; top: 0; width: {kit["width"]}px; height: {split.get("top_px", kit["height"])}px; overflow: hidden; z-index: 2; opacity: 0; pointer-events: none;
      -webkit-mask-image: linear-gradient(to bottom, #000 0%, #000 46%, rgba(0,0,0,0.62) 70%, rgba(0,0,0,0.16) 88%, transparent 100%);
      mask-image: linear-gradient(to bottom, #000 0%, #000 46%, rgba(0,0,0,0.62) 70%, rgba(0,0,0,0.16) 88%, transparent 100%);
    }}
    .split-media {{ width: {kit["width"]}px; height: {split.get("media_px", kit["height"])}px; object-fit: cover; object-position: {split.get("object_position", "center")}; filter: {split.get("filter", "none")}; }}
    .split-top-scrim {{ position: absolute; inset: 0; background: linear-gradient(180deg, rgba(10,9,7,0.56) 0%, rgba(10,9,7,0.14) 48%, rgba(10,9,7,0) 90%); }}
    .depth-top {{
      position: absolute; left: 145px; top: {headline_top_px}px; width: 790px; text-align: center;
      font-size: {headline_font_px}px; line-height: 0.98; letter-spacing: -1.5px; text-transform: uppercase;
      color: {accent}; text-shadow: 0 10px 36px rgba(0,0,0,0.82); z-index: 3; pointer-events: none; opacity: 0;
    }}
    .fg-person {{
      position: absolute; left: 0; top: 0; width: {kit["width"]}px; height: {kit["height"]}px; object-fit: cover; z-index: 4; pointer-events: none; opacity: 0;
      -webkit-mask-image: {mask};
      mask-image: {mask};
      filter: drop-shadow(0 6px 18px rgba(0,0,0,0.28));
    }}
    .hl-scrim {{ position: absolute; left: 0; right: 0; bottom: 0; height: 680px; z-index: 5; pointer-events: none; opacity: 0; background: linear-gradient(to top, rgba(10,9,7,0.78) 0%, rgba(10,9,7,0.34) 56%, rgba(10,9,7,0) 100%); }}
    .hl-box {{ position: absolute; left: 145px; top: 1245px; width: 790px; text-align: center; z-index: 6; pointer-events: none; }}
    .hl-ln {{ font-size: 56px; line-height: 1.20; color: {cap_txt}; text-shadow: 0 6px 28px rgba(6,5,4,0.96), 0 2px 6px rgba(0,0,0,0.98); white-space: nowrap; }}
    .hl-w {{ display: inline-block; opacity: 0; margin: 0 8px; vertical-align: baseline; }}
    .hl-gold {{ font-family: '{kit["engine_params"]["identity"].get("quote_font", kit["engine_params"]["identity"]["font"])}', serif; font-style: italic; color: {accent}; font-size: 68px; }}
    .live-grad {{ position: absolute; left: 0; right: 0; bottom: 0; height: 640px; background: linear-gradient(to top, {scrim} 0%, rgba(10,9,7,0.34) 54%, transparent 100%); opacity: 0; z-index: 1; pointer-events: none; }}
    .live-stage {{ position: absolute; left: 145px; top: 1215px; width: 790px; text-align: center; z-index: 5; pointer-events: none; }}
    .live-blk {{ position: absolute; left: 0; right: 0; top: 0; opacity: 0; text-shadow: 0 8px 30px rgba(6,5,4,0.96); }}
    .live-sm {{ display: block; font-size: 36px; line-height: 1.25; color: {accent}; margin-bottom: 6px; letter-spacing: 0.4px; }}
    .live-lg {{ display: block; font-size: 62px; line-height: 1.14; color: {cap_txt}; }}
    .live-ital {{ font-family: '{kit["engine_params"]["identity"].get("quote_font", kit["engine_params"]["identity"]["font"])}', serif; font-style: italic; color: {accent}; font-size: 74px; }}
    .live-warn {{ color: {warn}; }}
    .bw-grade {{ position: absolute; inset: 0; z-index: 1; opacity: 0; pointer-events: none; backdrop-filter: {grade_filter}; -webkit-backdrop-filter: {grade_filter}; background: radial-gradient(circle at 50% 45%, rgba(0,0,0,0) 40%, rgba(0,0,0,0.44) 100%); }}
    .top-scrim {{ position: absolute; left: 0; right: 0; top: 0; height: 420px; background: linear-gradient(180deg, rgba(10,9,7,0.68) 0%, rgba(10,9,7,0) 100%); z-index: 1; pointer-events: none; }}
    .inline-tag {{ position: absolute; left: 145px; top: 255px; width: 790px; display: flex; justify-content: center; align-items: center; gap: 12px; opacity: 0; z-index: 5; text-shadow: 0 6px 24px rgba(0,0,0,0.95); }}
    .inline-tag.pill {{ left: 170px; width: 740px; background: rgba(20,17,13,0.72); border: 1px solid rgba(230,210,168,0.42); padding: 10px 26px; border-radius: 999px; box-shadow: 0 12px 32px rgba(0,0,0,0.42); }}
    .inline-ico {{ width: 30px; height: 30px; flex-shrink: 0; filter: invert(90%) sepia(18%) saturate(460%) hue-rotate(345deg) brightness(98%); }}
    .inline-lbl {{ font-size: 36px; line-height: 1.2; color: {cap_txt}; }}
    .inline-lbl .ital {{ font-family: '{kit["engine_params"]["identity"].get("quote_font", kit["engine_params"]["identity"]["font"])}', serif; font-style: italic; color: {accent}; font-size: 46px; }}
    .split-pill {{ position: absolute; left: 145px; top: 1085px; width: 790px; z-index: 5; opacity: 0; display: flex; justify-content: center; align-items: center; pointer-events: none; }}
    .split-card {{ background: {bg_paper}; color: {ink}; border-radius: 18px; padding: 18px 28px; display: flex; align-items: center; gap: 18px; box-shadow: 0 18px 44px rgba(0,0,0,0.42); border: 1.5px solid {accent_sec}; max-width: 790px; font-family: 'OpenSauceOne', sans-serif; }}
    .split-card-ico {{ width: 34px; height: 34px; flex-shrink: 0; }}
    .split-card-t {{ font-size: 30px; font-weight: 700; line-height: 1.15; }}
    .split-card-s {{ font-size: 20px; font-weight: 400; opacity: 0.78; margin-top: 3px; }}
"""


def _media_tag(src: str, css_class: str, elem_id: str, dur: float, pos: str) -> str:
    if not src:
        return ""
    is_vid = src.lower().endswith((".mp4", ".webm", ".mov"))
    if is_vid:
        return f'<video id="{elem_id}" class="{css_class}" style="object-position:{escape(pos)};" src="{escape(src)}" muted playsinline data-start="0" data-duration="{dur:.2f}"></video>'
    return f'<img id="{elem_id}" class="{css_class}" style="object-position:{escape(pos)};" src="{escape(src)}" alt="" />'


def _icon_path(icon: str) -> str:
    if not icon:
        return ""
    return icon if "/" in icon else f"assets/icones/{icon if icon.endswith('.svg') else icon + '.svg'}"


def _live_blocks_html_and_js(kit: dict[str, Any], sc: dict[str, Any], dur: float, default_start: float = 0.2) -> tuple[str, list[str]]:
    blocks = list(sc.get("live_blocks") or sc.get("blocks") or [])
    if not blocks and (sc.get("caption_top") or sc.get("caption_main")):
        blocks = [{"at": 0.08, "until": max(0.35, dur - 0.24), "small": sc.get("caption_top", ""), "main": sc.get("caption_main", "")}]
    if not blocks:
        return "", []

    html_items: list[str] = []
    js_lines: list[str] = []
    stage_top = int(sc.get("live_stage_top_px", 1215))
    first_at = max(0.0, float(blocks[0].get("at", default_start)) - 0.15)
    js_lines.append(f"tl.fromTo('#lg', {{ opacity: 0 }}, {{ opacity: 1, duration: {_transition(kit, 'live_fade'):g} }}, {first_at:.3f});")

    for idx, blk in enumerate(blocks):
        bid = f"blk{idx}"
        sm = escape(str(blk.get("small", "")))
        main = escape(str(blk.get("main", "")))
        ital = escape(str(blk.get("accent_text", "")))
        warn = escape(str(blk.get("warn_text", "")))
        main_parts = [main] if main else []
        if warn:
            main_parts.append(f'<span class="live-warn">{warn}</span>')
        if ital:
            main_parts.append(f'<span class="live-ital">{ital}</span>')
        html_items.append(
            f'<div class="live-blk" id="{bid}"><span class="live-sm">{sm}</span><span class="live-lg">{" ".join(main_parts)}</span></div>'
        )
        at = float(blk.get("at", default_start + idx * 2.5))
        until = float(blk.get("until", dur - 0.24))
        js_lines.append(f"tl.fromTo('#{bid}', {{ opacity: 0, y: 18 }}, {{ opacity: 1, y: 0, duration: {_transition(kit, 'live_enter'):g}, ease: 'power3.out' }}, {at:.3f});")
        if idx < len(blocks) - 1:
            js_lines.append(f"tl.to('#{bid}', {{ opacity: 0, y: -12, duration: {_transition(kit, 'live_exit'):g}, immediateRender: false }}, {until:.3f});")
        else:
            exit_t = min(until, max(at + 0.3, dur - 0.22))
            js_lines.append(f"tl.to(['#{bid}', '#lg'], {{ opacity: 0, duration: {_transition(kit, 'live_end'):g}, immediateRender: false }}, {exit_t:.3f});")

    stage_html = f'<div class="live-grad" id="lg"></div><div class="live-stage" id="st" style="top:{stage_top}px;">{"".join(html_items)}</div>'
    return stage_html, js_lines


def _wrap_template(kit: dict[str, Any], sid: str, dur: float, css: str, body: str, tl_lines: list[str]) -> str:
    delay = kit["engine_params"].get("timing", {}).get("graphic_delay_s", 0)
    js_body = "\n      ".join(tl_lines)
    if delay and tl_lines:
        js_body += f"\\n      tl.shiftChildren({delay:g}, true, 0);"
    return f"""<template id="{sid}-template">
  <style>{css}
  </style>
  <div id="root" data-composition-id="{sid}" data-width="{kit['width']}" data-height="{kit['height']}" data-duration="{dur:.3f}">
    {body}
  </div>
  <script>
    (function () {{
      var C = (window.__cenas && window.__cenas['{sid}']) || {{ duracao: {dur:.3f} }};
      var dur = C.duracao || {dur:.3f};
      var tl = gsap.timeline({{ paused: true }});
      {js_body}
      window.__timelines = window.__timelines || {{}};
      window.__timelines['{sid}'] = tl;
    }})();
  </script>
</template>
"""


def _render_hook_or_split(sc: dict[str, Any], kit: dict[str, Any], sid: str, dur: float) -> str:
    colors = kit["colors"]
    stype = sc.get("type", "split_3_layer")
    broll_src = str(sc.get("broll_src") or "")
    cutout_src = str(sc.get("cutout_src") or "")
    headline = escape(str(sc.get("headline") or ""))
    split_dur = round(float(sc.get("split_duration_s", min(dur, 6.5 if stype == "hook_25d" else dur))), 3)
    broll_pos = str(sc.get("broll_position") or kit["engine_params"].get("split", {}).get("object_position", "center"))
    head_top = int(sc.get("headline_top_px", 240))
    head_px = int(sc.get("headline_font_px", 76))

    css = _base_css(kit, headline_top_px=head_top, headline_font_px=head_px)
    parts: list[str] = []
    js: list[str] = []

    if broll_src:
        media_el = _media_tag(broll_src, "split-media", "spt-media", split_dur, broll_pos)
        parts.append(f'<div class="split-top" id="spt">{media_el}<div class="split-top-scrim"></div></div>')
        js.append(f"tl.fromTo('#spt', {{ opacity: 0 }}, {{ opacity: 1, duration: {_transition(kit, 'split_enter'):g} }}, 0);")
        if not broll_src.lower().endswith((".mp4", ".webm", ".mov")):
            js.append(f"tl.fromTo('#spt-media', {{ scale: 1.05 }}, {{ scale: 1.0, duration: {split_dur:.3f}, ease: 'sine.out' }}, 0);")
    if headline:
        parts.append(f'<div class="depth-top" id="dpt" data-layout-allow-occlusion>{headline}</div>')
        js.append(f"tl.fromTo('#dpt', {{ opacity: 0, y: 16 }}, {{ opacity: 1, y: 0, duration: {_transition(kit, 'headline_enter'):g}, ease: 'power3.out' }}, 0.08);")
    if cutout_src:
        parts.append(f'<video class="fg-person" id="fg" src="{escape(cutout_src)}" muted playsinline data-start="0" data-duration="{split_dur:.2f}"></video>')
        js.append(f"tl.fromTo('#fg', {{ opacity: 0 }}, {{ opacity: 1, duration: {_transition(kit, 'foreground_enter'):g} }}, 0);")

    # Palavra-a-palavra da headline no gancho (hook_25d)
    hook_lines = sc.get("hook_lines") or []
    if hook_lines:
        ln_html: list[str] = []
        w_idx = 0
        for ln in hook_lines:
            words_html: list[str] = []
            for w in ln.get("words", []):
                wid = f"hw{w_idx}"
                w_idx += 1
                cls = "hl-w hl-gold" if w.get("gold") else "hl-w"
                words_html.append(f'<span class="{cls}" id="{wid}">{escape(str(w.get("text", "")))}</span>')
                at = float(w.get("at", 0.3 + w_idx * 0.4))
                ease = "back.out(1.4)" if w.get("gold") else "power2.out"
                js.append(f"tl.fromTo('#{wid}', {{ opacity: 0, y: 14 }}, {{ opacity: 1, y: 0, duration: {_transition(kit, 'hook_word'):g}, ease: '{ease}' }}, {at:.3f});")
            ln_html.append(f'<div class="hl-ln">{"".join(words_html)}</div>')
        parts.append(f'<div class="hl-scrim" id="hl-s"></div><div class="hl-box" id="hl">{"".join(ln_html)}</div>')
        js.append(f"tl.fromTo('#hl-s', {{ opacity: 0 }}, {{ opacity: 1, duration: {_transition(kit, 'hook_enter'):g} }}, 0);")
        hook_end = float(sc.get("hook_end_s", max(0.5, split_dur - 0.5)))
        js.append(f"tl.to('#hl', {{ opacity: 0, duration: {_transition(kit, 'hook_exit'):g}, immediateRender: false }}, {hook_end:.3f});")
        if not sc.get("live_blocks"):
            js.append(f"tl.to('#hl-s', {{ opacity: 0, duration: {_transition(kit, 'hook_scrim'):g}, immediateRender: false }}, dur - 0.22);")

    # Cartão split_pill opcional
    pill = sc.get("split_pill")
    if isinstance(pill, dict) and pill.get("title"):
        ico_src = _icon_path(str(pill.get("icon", "sparkles")))
        sub = f'<div class="split-card-s">{escape(str(pill.get("subtitle", "")))}</div>' if pill.get("subtitle") else ""
        parts.append(
            f'<div class="split-pill" id="sp-pill"><div class="split-card">'
            f'<img class="split-card-ico" src="{escape(ico_src)}" alt="" />'
            f'<div><div class="split-card-t">{escape(str(pill["title"]))}</div>{sub}</div>'
            f"</div></div>"
        )
        p_at = float(pill.get("at", 0.4))
        p_until = float(pill.get("until", max(p_at + 0.5, split_dur - 0.3)))
        js.append(f"tl.fromTo('#sp-pill', {{ opacity: 0, y: 16 }}, {{ opacity: 1, y: 0, duration: {_transition(kit, 'pill_enter'):g}, ease: 'back.out(1.4)' }}, {p_at:.3f});")
        js.append(f"tl.to('#sp-pill', {{ opacity: 0, y: -10, duration: {_transition(kit, 'pill_exit'):g}, immediateRender: false }}, {p_until:.3f});")

    fade_targets = [sel for sel, cond in (("#dpt", headline), ("#fg", cutout_src), ("#spt", broll_src)) if cond]
    if fade_targets:
        fade_at = max(0.3, split_dur - 0.22)
        js.append(f"tl.to({fade_targets!r}, {{ opacity: 0, duration: {_transition(kit, 'split_exit'):g}, immediateRender: false }}, {fade_at:.3f});")

    stage_html, stage_js = _live_blocks_html_and_js(kit, sc, dur, default_start=max(0.2, split_dur + 0.1))
    if stage_html:
        parts.append(stage_html)
        js.extend(stage_js)

    return _wrap_template(kit, sid, dur, css, "\n    ".join(parts), js)


def _render_bw_quote(sc: dict[str, Any], kit: dict[str, Any], sid: str, dur: float) -> str:
    colors = kit["colors"]
    accent = colors["accent"]
    cap_txt = colors["caption_text"]
    warn = colors.get("warn", colors["accent"])
    extra_css = f"""
    .top-scrim {{ height: 480px; background: linear-gradient(180deg, rgba(10,9,7,0.84) 0%, rgba(10,9,7,0.42) 55%, rgba(10,9,7,0) 100%); }}
    #cycle-wrap {{ position: absolute; left: 145px; top: 245px; width: 790px; height: 260px; z-index: 4; pointer-events: none; opacity: 0; }}
    .c-node {{ position: absolute; font-size: 34px; line-height: 1.15; color: {cap_txt}; text-shadow: 0 6px 22px rgba(0,0,0,0.98), 0 2px 6px rgba(0,0,0,1); opacity: 0; }}
    .c-node .ital {{ font-family: '{kit["engine_params"]["identity"].get("quote_font", kit["engine_params"]["identity"]["font"])}', serif; font-style: italic; color: {accent}; font-size: 42px; }}
    .c-node.err {{ color: {warn}; text-align: center; width: 100%; left: 0; top: 120px; font-size: 40px; text-shadow: 0 4px 20px rgba(0,0,0,0.98), 0 1px 6px rgba(0,0,0,1); }}
    #c-svg {{ position: absolute; left: 0; top: 0; width: 790px; height: 260px; }}
    #c-arc1, #c-arc2 {{ fill: none; stroke: {accent}; stroke-width: 2.8; stroke-linecap: round; stroke-dasharray: 280; stroke-dashoffset: 280; opacity: 0.85; }}
    #punch-box {{ position: absolute; left: 145px; top: 1215px; width: 790px; text-align: center; font-size: 62px; line-height: 1.14; color: {cap_txt}; z-index: 5; opacity: 0; text-shadow: 0 8px 30px rgba(0,0,0,0.96); }}
    #punch-box .err {{ color: {warn}; font-family: '{kit["engine_params"]["identity"].get("quote_font", kit["engine_params"]["identity"]["font"])}', serif; font-style: italic; font-size: 76px; }}
    """
    css = _base_css(kit) + extra_css
    parts = ['<div class="top-scrim"></div>', '<div class="bw-grade" id="bw"></div>']
    js: list[str] = []

    bw_in = float(sc.get("bw_start_s", 0.0))
    bw_out = float(sc.get("bw_end_s", max(0.3, dur - 0.28)))
    js.append(f"tl.fromTo('#bw', {{ opacity: 0 }}, {{ opacity: 1, duration: {_transition(kit, 'quote_enter'):g} }}, {bw_in:.3f});")
    js.append(f"tl.to('#bw', {{ opacity: 0, duration: {_transition(kit, 'quote_exit'):g}, immediateRender: false }}, {bw_out:.3f});")

    nodes = sc.get("cycle_nodes") or []
    if nodes:
        n_html: list[str] = []
        js.append(f"tl.fromTo('#cycle-wrap', {{ opacity: 0 }}, {{ opacity: 1, duration: {_transition(kit, 'cycle_enter'):g} }}, 0.25);")
        positions = ['style="left:25px;top:22px;"', 'style="right:25px;top:22px;"', 'class="c-node err"']
        for idx, nd in enumerate(nodes[:3]):
            nid = f"cn{idx}"
            cls_attr = positions[idx] if idx == 2 else f'class="c-node" {positions[idx]}'
            txt = escape(str(nd.get("text", "")))
            ital = f' <span class="ital">{escape(str(nd["ital"]))}</span>' if nd.get("ital") else ""
            n_html.append(f'<div {cls_attr} id="{nid}">{txt}{ital}</div>')
            at = float(nd.get("at", 0.4 + idx * 1.5))
            if idx == 1:
                js.append(f"tl.to('#c-arc1', {{ strokeDashoffset: 0, duration: {_transition(kit, 'arc_first'):g}, ease: 'power2.out' }}, {max(0.2, at - 0.2):.3f});")
            if idx == 2:
                js.append(f"tl.to('#c-arc2', {{ strokeDashoffset: 0, duration: {_transition(kit, 'arc_second'):g}, ease: 'power2.out' }}, {max(0.2, at - 0.1):.3f});")
            js.append(f"tl.fromTo('#{nid}', {{ opacity: 0, y: 14 }}, {{ opacity: 1, y: 0, duration: {_transition(kit, 'node_enter'):g}, ease: 'power3.out' }}, {at:.3f});")
        parts.append(
            '<div id="cycle-wrap"><svg id="c-svg" viewBox="0 0 790 260">'
            '<path id="c-arc1" d="M 270 42 Q 395 12 520 42" />'
            '<path id="c-arc2" d="M 590 75 Q 530 112 460 118" />'
            f'</svg>{"".join(n_html)}</div>'
        )
        js.append(f"tl.to('#cycle-wrap', {{ opacity: 0, duration: {_transition(kit, 'cycle_exit'):g}, immediateRender: false }}, {max(0.4, dur - 0.28):.3f});")

    punch = sc.get("punch")
    if isinstance(punch, dict) and (punch.get("top") or punch.get("highlight")):
        p_top = escape(str(punch.get("top", "")))
        p_hi = escape(str(punch.get("highlight", "")))
        parts.append(f'<div class="live-grad" id="lg"></div><div id="punch-box">{p_top}<br/><span class="err">{p_hi}</span></div>')
        p_at = float(punch.get("at", max(0.5, dur * 0.6)))
        js.append(f"tl.fromTo(['#lg', '#punch-box'], {{ opacity: 0, y: 18 }}, {{ opacity: 1, y: 0, duration: {_transition(kit, 'punch_enter'):g}, ease: 'power3.out' }}, {p_at:.3f});")
        js.append(f"tl.to(['#punch-box', '#lg'], {{ opacity: 0, duration: {_transition(kit, 'punch_exit'):g}, immediateRender: false }}, {max(p_at + 0.3, dur - 0.26):.3f});")

    stage_html, stage_js = _live_blocks_html_and_js(kit, sc, dur)
    if stage_html and not punch:
        parts.append(stage_html)
        js.extend(stage_js)

    return _wrap_template(kit, sid, dur, css, "\n    ".join(parts), js)


def _render_inline_tag(sc: dict[str, Any], kit: dict[str, Any], sid: str, dur: float) -> str:
    css = _base_css(kit)
    icon_src = _icon_path(str(sc.get("icon", "arrow-up-right")))
    label = escape(str(sc.get("label") or sc.get("headline") or ""))
    label_ital = escape(str(sc.get("label_ital") or ""))
    pill_cls = "inline-tag pill" if sc.get("pill", True) else "inline-tag"
    ico_html = f'<img class="inline-ico" src="{escape(icon_src)}" alt="" />' if icon_src else ""
    ital_html = f' <span class="ital">{label_ital}</span>' if label_ital else ""
    body = f'<div class="top-scrim"></div>\n    <div class="{pill_cls}" id="tag">{ico_html}<span class="inline-lbl">{label}{ital_html}</span></div>'
    at = float(sc.get("at", 0.6))
    until = float(sc.get("until", max(at + 0.3, dur - 0.26)))
    js = [
        f"tl.fromTo('#tag', {{ opacity: 0, y: 14 }}, {{ opacity: 1, y: 0, duration: {_transition(kit, 'tag_enter'):g}, ease: 'power3.out' }}, {at:.3f});",
        f"tl.to('#tag', {{ opacity: 0, duration: {_transition(kit, 'tag_exit'):g}, immediateRender: false }}, {until:.3f});",
    ]
    return _wrap_template(kit, sid, dur, css, body, js)


def _render_cinema_25d(sc: dict[str, Any], kit: dict[str, Any], sid: str, dur: float) -> str:
    colors = kit["colors"]
    accent = colors["accent"]
    cap_txt = colors["caption_text"]
    extra = f"""
    #c-bg-wrap {{ position: absolute; inset: 0; overflow: hidden; z-index: 1; opacity: 0; }}
    #c-bg-img {{ width: {kit["width"]}px; height: {kit["height"]}px; object-fit: cover; filter: brightness(0.76) contrast(1.08); }}
    #c-bg-scrim {{ position: absolute; inset: 0; z-index: 1; background: linear-gradient(180deg, rgba(20,17,13,0.68) 0%, rgba(20,17,13,0.16) 45%, rgba(16,13,10,0.92) 82%, rgba(12,10,8,0.98) 100%); }}
    #c-title {{ position: absolute; left: 145px; top: 265px; width: 790px; text-align: center; font-size: 76px; line-height: 0.98; color: {cap_txt}; z-index: 2; opacity: 0; text-shadow: 0 10px 34px rgba(0,0,0,0.95); }}
    #c-title .ital {{ font-family: '{kit["engine_params"]["identity"].get("quote_font", kit["engine_params"]["identity"]["font"])}', serif; font-style: italic; color: {accent}; font-size: 92px; }}
    #c-fg {{ position: absolute; left: 0; top: 0; width: {kit["width"]}px; height: {kit["height"]}px; object-fit: cover; z-index: 4; pointer-events: none; opacity: 0; }}
    """
    css = _base_css(kit) + extra
    bg_src = escape(str(sc.get("bg_src") or sc.get("broll_src") or ""))
    cutout_src = escape(str(sc.get("cutout_src") or ""))
    head = escape(str(sc.get("headline") or ""))
    head_ital = escape(str(sc.get("headline_ital") or ""))
    parts: list[str] = []
    js: list[str] = []
    if bg_src:
        parts.append(f'<div id="c-bg-wrap"><img id="c-bg-img" src="{bg_src}" alt="" /><div id="c-bg-scrim"></div></div>')
        js.append(f"tl.fromTo('#c-bg-wrap', {{ opacity: 0 }}, {{ opacity: 1, duration: {_transition(kit, 'cinema_enter'):g} }}, 0);")
        js.append(f"tl.fromTo('#c-bg-img', {{ scale: 1.0 }}, {{ scale: 1.10, duration: {dur:.3f}, ease: 'none' }}, 0);")
    if cutout_src:
        parts.append(f'<video id="c-fg" src="{cutout_src}" muted playsinline data-start="0" data-duration="{dur:.2f}"></video>')
        js.append(f"tl.fromTo('#c-fg', {{ opacity: 0 }}, {{ opacity: 1, duration: {_transition(kit, 'cinema_foreground'):g} }}, 0);")
    if head or head_ital:
        title_html = head + (f'<br/><span class="ital">{head_ital}</span>' if head_ital else "")
        parts.append(f'<div id="c-title" data-layout-allow-occlusion>{title_html}</div>')
        js.append(f"tl.fromTo('#c-title', {{ opacity: 0, y: 20 }}, {{ opacity: 1, y: 0, duration: {_transition(kit, 'cinema_title'):g}, ease: 'back.out(1.5)' }}, 0.14);")
    fade = [s for s, ok in (("#c-title", head or head_ital), ("#c-fg", cutout_src), ("#c-bg-wrap", bg_src)) if ok]
    if fade:
        js.append(f"tl.to({fade!r}, {{ opacity: 0, duration: {_transition(kit, 'cinema_exit'):g}, immediateRender: false }}, {max(0.2, dur - 0.24):.3f});")
    return _wrap_template(kit, sid, dur, css, "\n    ".join(parts), js)


def render_scene_html(sc: dict[str, Any], kit: dict[str, Any]) -> str:
    """Renderiza HTML completo de sub-composição para qualquer tipo de cena Padrão Ouro v2."""
    sid = str(sc["id"])
    dur = round(float(sc["end"]) - float(sc["start"]), 3)
    stype = sc.get("type", "live_camera")

    if stype in ("hook_25d", "split_3_layer"):
        return _render_hook_or_split(sc, kit, sid, dur)
    if stype == "bw_quote":
        return _render_bw_quote(sc, kit, sid, dur)
    if stype == "inline_tag":
        return _render_inline_tag(sc, kit, sid, dur)
    if stype == "cinema_25d":
        return _render_cinema_25d(sc, kit, sid, dur)
    if stype == "live_blocks":
        css = _base_css(kit)
        stage_html, stage_js = _live_blocks_html_and_js(kit, sc, dur)
        return _wrap_template(kit, sid, dur, css, stage_html, stage_js)

    # Fallback compatível com v1 (live_camera / topic_card / genérico)
    css = _base_css(kit)
    parts: list[str] = []
    js: list[str] = []
    headline = escape(str(sc.get("headline") or ""))
    if headline:
        parts.append(f'<div class="depth-top" id="dpt">{headline}</div>')
        js.append(f"tl.fromTo('#dpt', {{ opacity: 0, y: 16 }}, {{ opacity: 1, y: 0, duration: {_transition(kit, 'title_enter'):g}, ease: 'power3.out' }}, 0.08);")
        js.append(f"tl.to('#dpt', {{ opacity: 0, duration: {_transition(kit, 'title_exit'):g}, immediateRender: false }}, {max(0.3, dur - 0.24):.3f});")
    stage_html, stage_js = _live_blocks_html_and_js(kit, sc, dur)
    if stage_html:
        parts.append(stage_html)
        js.extend(stage_js)
    return _wrap_template(kit, sid, dur, css, "\n    ".join(parts), js)


def _rich_title(kit, raw: str, accent_hex: str) -> str:
    parts = re.split(r"(\*[^*]+\*)", escape(raw))
    out: list[str] = []
    for p in parts:
        if len(p) >= 2 and p.startswith("*") and p.endswith("*"):
            out.append(f'<span style="font-family:{kit["engine_params"]["identity"].get("quote_font", kit["engine_params"]["identity"]["font"])},serif;font-style:italic;color:{accent_hex};">{p[1:-1]}</span>')
        else:
            out.append(p)
    return "".join(out)


def render_end_card_html(card: dict[str, Any], kit: dict[str, Any], dur: float, *, fade_in_bg: bool = False) -> str:
    """Renderiza sub-composição do cartão final (`_end_card`)."""
    colors = kit["colors"]
    bg_paper = colors["bg_paper"]
    ink = colors["ink"]
    accent_sec = colors.get("accent_secondary", colors["accent"])
    btn_bg = colors["accent"]
    init_opacity = "0" if fade_in_bg else "1"
    css = f"""{_SHARED_FONTS_CSS}
    #root {{ width: {kit["width"]}px; height: {kit["height"]}px; position: relative; overflow: hidden; font-family: '{kit["engine_params"]["identity"]["fallback_font"]}', sans-serif; }}
    #fim {{ position: absolute; inset: 0; background: {bg_paper}; color: {ink}; opacity: {init_opacity}; }}
    #fim-logo {{ position: absolute; left: 260px; top: 440px; width: 560px; height: 280px; background-position: center; background-size: contain; background-repeat: no-repeat; opacity: 0; }}
    #fim-tit {{ position: absolute; left: 145px; width: 790px; top: 760px; text-align: center; font-size: 64px; font-weight: 900; line-height: 1.15; opacity: 0; }}
    #fim-sub {{ position: absolute; left: 145px; width: 790px; top: 920px; text-align: center; font-family: 'Caveat', serif; font-size: 58px; font-weight: 700; opacity: 0; }}
    #fim-bt {{ position: absolute; left: 190px; width: 700px; height: 132px; top: 1060px; border-radius: 36px; background: {btn_bg}; color: {ink}; display: flex; align-items: center; justify-content: center; font-size: 44px; font-weight: 900; box-shadow: 0 18px 42px rgba(42,36,30,0.18); border: 2px solid {accent_sec}; opacity: 0; }}
    """
    logo_src = str(card.get("logo_src") or card.get("logo") or "")
    logo_div = f'<div id="fim-logo" style="background-image:url({escape(logo_src)});"></div>' if logo_src else ""
    title_html = _rich_title(kit, str(card.get("title") or card.get("titulo") or ""), accent_sec)
    sub_txt = str(card.get("subtitle") or card.get("sub") or "")
    sub_div = f'<div id="fim-sub">{escape(sub_txt)}</div>' if sub_txt else ""
    cta_txt = escape(str(card.get("cta") or card.get("botao") or "Saiba Mais"))
    body = f'<div id="fim">{logo_div}<div id="fim-tit">{title_html}</div>{sub_div}<div id="fim-bt">{cta_txt}</div></div>'

    js = (
        [f"tl.fromTo('#fim', {{ opacity: 0 }}, {{ opacity: 1, duration: {_transition(kit, 'end_enter'):g} }}, 0);"]
        if fade_in_bg
        else ["tl.set('#fim', { opacity: 1 }, 0);"]
    )
    if logo_div:
        js.append(f"tl.fromTo('#fim-logo', {{ opacity: 0, y: 40 }}, {{ opacity: 1, y: 0, duration: {_transition(kit, 'logo_enter'):g}, ease: 'back.out(1.7)' }}, 0.08);")
    js.append(f"tl.fromTo('#fim-tit', {{ opacity: 0, y: 26 }}, {{ opacity: 1, y: 0, duration: {_transition(kit, 'end_title'):g}, ease: 'back.out(1.8)' }}, 0.14);")
    if sub_div:
        js.append(f"tl.fromTo('#fim-sub', {{ opacity: 0, y: 24 }}, {{ opacity: 1, y: 0, duration: {_transition(kit, 'end_subtitle'):g}, ease: 'power3.out' }}, 0.24);")
    js.append(f"tl.fromTo('#fim-bt', {{ opacity: 0, y: 26 }}, {{ opacity: 1, y: 0, duration: {_transition(kit, 'end_button'):g}, ease: 'back.out(1.8)' }}, 0.34);")
    return _wrap_template(kit, "_end_card", dur, css, body, js)
