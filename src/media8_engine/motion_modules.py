"""Primitivas de composição com IDs, assets e seletores isolados por instância."""

import json
import re
import subprocess
from html import escape
from typing import Annotated, Literal

from pydantic import Field

from .edit_events import bind, frame
from .editorial_schema import ID, Closed, Label, Pos, Scale, Secs, asset, check

Ratio = Annotated[float, Field(ge=0, le=1)]


class Split(Closed):
    base: str
    top: str
    foreground: str
    height_ratio: Annotated[float, Field(gt=0, lt=1)]
    feather: Annotated[list[Ratio], Field(min_length=2, max_length=2)]


class Behind(Closed):
    text: str = Field(min_length=1)
    mask_asset: str
    font_token: str
    depth_px: Scale


class Pulse(Closed):
    scale_from: Scale
    scale_peak: Scale
    scale_to: Scale
    origin: Annotated[list[Ratio], Field(min_length=2, max_length=2)]
    ease: Literal["linear", "none", "power2.inOut", "power2.out", "sine.inOut"]


class Headline(Closed):
    tokens: Annotated[list[Label], Field(min_length=1)]
    font_token: str
    max_lines: Pos


class Glass(Closed):
    variant: Literal["pill", "card", "lower_third"]
    title: str
    subtitle: str
    radius_px: Secs
    refraction_strength: Secs
    tint_token: str
    safe_contrast: Literal[True]
    luminance: Ratio = 0.5


class PresenterEvent(Closed):
    start: Secs
    end: Secs
    action: Literal["point", "idle", "emphasize"] = "point"
    target_xy: Annotated[list[Ratio], Field(min_length=2, max_length=2)] | None = None


class CharacterPresenter25D(Closed):
    character_asset: str
    rig_asset: str | None = None
    envelope_asset: str = "assets/gerado/voice-envelope.json"
    narration_source: str | None = None
    position: Literal["bottom-left", "bottom-right", "custom"] = "bottom-left"
    scale: Scale = 1.0
    wand_length_px: Annotated[int, Field(ge=40, le=600)] = 240
    wand_fixed_length: bool = True
    wand_direction_only: bool = True
    hide_on_final_card: bool = True
    events: list[PresenterEvent] = Field(default_factory=list)


class Instance(Closed):
    id: ID
    module: str
    scene: ID
    track: int = Field(ge=0)
    layer: int = Field(ge=0)
    at: float | str
    occurrence: Pos = Field(default=None)
    duration: float | str
    area: Annotated[list[Ratio], Field(min_length=4, max_length=4)]
    props: dict


MODULES = {
    "split-3layer": ("2.0.0", Split),
    "text-behind-subject": ("1.0.0", Behind),
    "beat-zoom-pulse": ("1.0.0", Pulse),
    "kinetic-headline": ("1.0.0", Headline),
    "liquid-glass-card": ("1.0.0", Glass),
    "character-presenter-25d": ("1.0.0", CharacterPresenter25D),
}

_SVG_UNSAFE_RE = re.compile(r"<\s*script\b|javascript\s*:|\bon[a-z]+\s*=", re.IGNORECASE)
_XML_DECL_RE = re.compile(r"^\s*<\?xml[^>]*\?>\s*", re.IGNORECASE)


def has_alpha(path):
    if path.suffix.lower() in {".png", ".webp"}:
        from PIL import Image

        with Image.open(path) as image:
            return "A" in image.getbands() or "transparency" in image.info
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=pix_fmt:stream_tags=alpha_mode",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode:
        return False
    for stream in json.loads(proc.stdout)["streams"]:
        if (
            stream.get("pix_fmt", "").startswith(
                ("yuva", "rgba", "bgra", "argb", "gbrap")
            )
            or stream.get("tags", {}).get("alpha_mode") == "1"
        ):
            return True
    return False


def media(hf, assets, key, *, alpha=False, css=""):
    if key not in assets:
        raise ValueError("ID de asset inexistente: " + str(key))
    rel = assets[key]
    if not isinstance(rel, str) or not rel.startswith("assets/"):
        raise ValueError("Asset deve apontar para hf/assets")
    path = asset(hf, rel)
    if not path.is_file() or (alpha and not has_alpha(path)):
        raise ValueError("Asset ausente ou sem alfa: " + key)
    src = escape(rel, quote=True)
    style = (
        'style="position:absolute;inset:0;width:100%;height:100%;object-fit:cover;'
        + css
        + '"'
    )
    if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
        return f'<img {style} src="{src}" alt="">'
    return f'<video {style} src="{src}" muted playsinline></video>'


def _resolve_hf_rel(hf, assets, key_or_rel):
    rel = assets.get(key_or_rel, key_or_rel)
    if not isinstance(rel, str) or not rel.startswith("assets/"):
        raise ValueError("Asset deve apontar para hf/assets: " + str(key_or_rel))
    return asset(hf, rel)


def font(tokens, key):
    if key not in ("font", "fallback_font", "quote_font") or key not in tokens:
        raise ValueError("Token de fonte inexistente: " + key)
    return tokens[key]


def compose(spec, resolved, hf, events, duration, prior=None):
    instances = []
    seen = set()
    locked = {sc["id"] for sc in spec.get("scenes", []) if sc.get("locked")}
    if spec.get("motion_instances") is not None and not isinstance(
        spec["motion_instances"], list
    ):
        raise ValueError("/motion_instances: lista obrigatória")
    old = [item for item in (prior or []) if item["scene"] in locked]
    raw = [
        item
        for item in spec.get("motion_instances", [])
        if item.get("scene") not in locked
        or not any(entry["scene"] == item.get("scene") for entry in old)
    ]
    if prior:
        raw += [
            {k: v for k, v in rec.items() if k in Instance.model_fields} for rec in old
        ]
    scenes = {s["id"]: s for s in spec.get("scenes", [])}
    tokens = resolved["effective"]["identity"]
    assets = spec.get("assets", {})
    elements = []
    fps = events["fps"]
    for item in raw:
        inst = check(Instance, item, "/motion_instances")
        if inst.id in seen:
            raise ValueError("ID de instância repetido")
        seen.add(inst.id)
        name, _, version = inst.module.partition("@")
        if name not in MODULES:
            raise ValueError("Motion Module inexistente")
        exact, model = MODULES[name]
        if version not in (exact, "v" + exact.split(".")[0]):
            raise ValueError("Versão de módulo inexistente")
        props = check(model, inst.props, "/motion_instances/" + inst.id + "/props")
        a, b = bind(item, events, duration)
        if inst.scene != "main":
            scene = scenes.get(inst.scene)
            if (
                not scene
                or a < frame(scene["start"], fps)
                or b > frame(scene["end"], fps)
            ):
                raise ValueError("Instância fora da cena")
        x, y, w, h = inst.area
        if w <= 0 or h <= 0 or x + w > 1.0000001 or y + h > 1.0000001:
            raise ValueError("Área fora do viewport")
        for other in instances:
            ox, oy, ow, oh = other["area"]
            if (
                a < other["end_frame"]
                and other["start_frame"] < b
                and x < ox + ow
                and ox < x + w
                and y < oy + oh
                and oy < y + h
            ):
                if name == "liquid-glass-card" and other["module"].startswith(
                    "liquid-glass-card@"
                ):
                    raise ValueError("Vidro sobre vidro")
                if (inst.layer, inst.track) == (other["layer"], other["track"]):
                    raise ValueError("Conflito de camada e trilha")
        style = f"position:absolute;left:{x:.6%};top:{y:.6%};width:{w:.6%};height:{h:.6%};z-index:{inst.layer};overflow:hidden;visibility:hidden"
        if name == "split-3layer":
            if props.feather[0] >= props.feather[1]:
                raise ValueError("Feather desordenado")
            mask = f"mask-image:linear-gradient(to bottom,black {props.feather[0]:.4%},transparent {props.feather[1]:.4%});"
            body = (
                media(hf, assets, props.base)
                + media(hf, assets, props.top, css=f"height:{props.height_ratio:.4%};")
                + media(hf, assets, props.foreground, alpha=True, css=mask)
            )
        elif name == "text-behind-subject":
            body = (
                f'<span style="position:absolute;inset:0;display:grid;place-content:center;font-family:{font(tokens, props.font_token)};color:{tokens["caption"]};text-shadow:0 {props.depth_px:g}px {tokens["ink"]}">{escape(props.text)}</span>'
                + media(hf, assets, props.mask_asset, alpha=True)
            )
        elif name == "beat-zoom-pulse":
            body = '<video src="assets/cut.mp4" muted playsinline style="width:100%;height:100%;object-fit:cover"></video>'
        elif name == "kinetic-headline":
            body = " ".join(
                '<span style="display:inline-block">' + escape(word) + "</span>"
                for word in props.tokens
            )
            style += f";font-family:{font(tokens, props.font_token)};color:{tokens['caption']};display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:{props.max_lines}"
        elif name == "character-presenter-25d":
            if not any(
                skill["ref"] == "character-presenter-25d@1.0.0"
                for skill in resolved["skills_used"]
            ):
                raise ValueError("character-presenter-25d requer skill character-presenter-25d@1.0.0")
            if props.character_asset not in assets and not str(props.character_asset).startswith("assets/"):
                raise ValueError("ID de asset inexistente: " + str(props.character_asset))
            char_path = _resolve_hf_rel(hf, assets, props.character_asset)
            if not char_path.is_file() or char_path.suffix.lower() != ".svg":
                raise ValueError("character_asset deve apontar para um SVG existente em hf/assets")
            svg_body = _XML_DECL_RE.sub("", char_path.read_text(encoding="utf-8"))
            if _SVG_UNSAFE_RE.search(svg_body):
                raise ValueError("character_asset SVG contém script ou handler inline não permitido")
            rig_data = {}
            if props.rig_asset:
                rig_path = _resolve_hf_rel(hf, assets, props.rig_asset)
                if not rig_path.is_file():
                    raise ValueError("rig_asset ausente: " + str(props.rig_asset))
                rig_data = json.loads(rig_path.read_text(encoding="utf-8"))
            elif char_path.with_name("rig.json").is_file():
                rig_data = json.loads(char_path.with_name("rig.json").read_text(encoding="utf-8"))
            env_data = {"rms": []}
            if props.envelope_asset:
                env_path = _resolve_hf_rel(hf, assets, props.envelope_asset)
                if env_path.is_file():
                    env_data = json.loads(env_path.read_text(encoding="utf-8"))
            align_css = "flex-end" if props.position != "bottom-right" else "flex-end"
            just_css = "flex-end" if props.position == "bottom-right" else "flex-start"
            origin_css = "bottom right" if props.position == "bottom-right" else "bottom left"
            origin_norm = [x + w / 2, y + h * 0.65]
            payload_json = json.dumps(
                {
                    "fps": fps,
                    "rig": rig_data,
                    "envelope": env_data,
                    "events": [ev.model_dump() for ev in props.events],
                    "wandLengthPx": props.wand_length_px,
                    "wandFixedLength": props.wand_fixed_length,
                    "wandDirectionOnly": props.wand_direction_only,
                    "hideOnFinalCard": props.hide_on_final_card,
                    "originNorm": origin_norm,
                },
                ensure_ascii=True,
                separators=(",", ":"),
            ).replace("<", "\\u003c")
            body = (
                f'<div class="m8-presenter-stage" style="position:relative;width:100%;height:100%;display:flex;align-items:{align_css};justify-content:{just_css};transform:scale({props.scale:g});transform-origin:{origin_css};">'
                f"{svg_body}</div>"
                f'<script type="application/json" id="m8p-{inst.id}">{payload_json}</script>'
            )
        else:
            if (
                props.tint_token not in {"accent", "paper", "ink", "caption"}
                or props.tint_token not in tokens
            ):
                raise ValueError("Token de matiz inválido")
            if not any(
                skill["ref"] == "apple-liquid-glass@1.0.0"
                for skill in resolved["skills_used"]
            ):
                raise ValueError("liquid-glass-card requer apple-liquid-glass@1.0.0")
            style += f";border-radius:{props.radius_px:g}px;border-color:{tokens[props.tint_token]};display:grid;align-content:center"
            body = f"<strong>{escape(props.title)}</strong><span>{escape(props.subtitle)}</span>"
        elements.append(
            f'<div id="m8m-{inst.id}" data-module="{name}@{exact}" data-start="{a / fps:g}" data-duration="{(b - a) / fps:g}" data-track-index="{inst.track}" style="{style}">{body}</div>'
        )
        instances.append(
            {**item, "module": name + "@" + exact, "start_frame": a, "end_frame": b}
        )
    return instances, "".join(elements)


def runtime(instances, fps, *, end_card_start_frame=None):
    if not instances:
        return ""
    items = json.dumps(instances, ensure_ascii=True, separators=(",", ":")).replace(
        "<", "\\u003c"
    )
    end_card_lit = "null" if end_card_start_frame is None else str(int(end_card_start_frame))
    return """<script type="module">
const items=ITEMS;
const glass=new Map();
const presenters=new Map();
for(const i of items.filter(v=>v.module.startsWith('liquid-glass-card@'))){
 const {liquidGlass}=await import('./assets/skills/apple-liquid-glass/1.0.0/liquid-glass.js');
 const element=document.getElementById('m8m-'+i.id);
 glass.set(i.id,liquidGlass(element,{refract:i.props.refraction_strength>0,luminance:i.props.luminance}));
 document.querySelector('#lg-refract-'+element.id+' feDisplacementMap').setAttribute('scale',i.props.refraction_strength);
 element.style.borderRadius=i.props.radius_px+'px';
}
for(const i of items.filter(v=>v.module.startsWith('character-presenter-25d@'))){
 const {createCharacterPresenter25D}=await import('./assets/skills/character-presenter-25d/1.0.0/presenter-25d.js');
 const element=document.getElementById('m8m-'+i.id);
 const stage=element?element.querySelector('.m8-presenter-stage'):null;
 const cfgNode=document.getElementById('m8p-'+i.id);
 const cfg=cfgNode?JSON.parse(cfgNode.textContent||'{}'):{};
 if(stage){presenters.set(i.id,createCharacterPresenter25D(stage,cfg));}
}
function ease(x,type){if(type==='power2.out')return 1-(1-x)**3;if(type==='power2.inOut')return x<.5?4*x**3:1-(-2*x+2)**3/2;if(type==='sine.inOut')return (1-Math.cos(Math.PI*x))/2;return x;}
function seek(t){const f=Math.floor(t*FPS+0.5);
 for(const i of items){const e=document.getElementById('m8m-'+i.id), p=i.props, active=f>=i.start_frame&&f<i.end_frame;
 e.style.visibility=active?'visible':'hidden';if(!active)continue;
 const x=Math.max(0,Math.min(1,(f-i.start_frame)/Math.max(1,i.end_frame-i.start_frame-1)));
 if(i.module.startsWith('beat-zoom-pulse')){const z=x<=.5?p.scale_from+(p.scale_peak-p.scale_from)*ease(x*2,p.ease):p.scale_peak+(p.scale_to-p.scale_peak)*ease(x*2-1,p.ease);
 const v=e.firstElementChild;v.style.transformOrigin=p.origin.map(k=>(k*100)+'%').join(' ');v.style.transform='scale('+z+')';}
 if(i.module.startsWith('kinetic-headline')){[...e.children].forEach((s,n)=>s.style.opacity=x*i.props.tokens.length>=n?'1':'0');}
 if(glass.has(i.id))glass.get(i.id).seek(t,p.luminance);
 if(presenters.has(i.id))presenters.get(i.id).seek((f-i.start_frame)/FPS,f,END_CARD_START_FRAME);
 for(const v of e.querySelectorAll('video')){if(v.readyState>0)v.currentTime=i.module.startsWith("beat-zoom-pulse")?f/FPS:(f-i.start_frame)/FPS;}
 }}
window.m8SeekModules=seek;const timeline=window.__timelines.main;const maxEnd=Math.max(...items.map(v=>v.end_frame/FPS),0);if(timeline&&maxEnd>0){const clock={t:0};timeline.to(clock,{t:maxEnd,duration:maxEnd,ease:'none',onUpdate:()=>seek(clock.t)},0);}if(timeline){timeline.eventCallback('onUpdate',()=>seek(timeline.time()));seek(timeline.time());}
</script>""".replace("FPS", str(fps)).replace("ITEMS", items).replace("END_CARD_START_FRAME", end_card_lit)
