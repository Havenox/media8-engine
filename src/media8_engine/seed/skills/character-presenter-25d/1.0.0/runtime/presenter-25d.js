function clamp(v, lo, hi) {
  return v < lo ? lo : v > hi ? hi : v;
}

function easeInOutCubic(x) {
  const u = clamp(x, 0, 1);
  return u < 0.5 ? 4 * u * u * u : 1 - ((-2 * u + 2) ** 3) / 2;
}

function hash01(n) {
  const x = Math.sin(n * 127.1 + 311.7) * 43758.5453123;
  return x - Math.floor(x);
}

function envelopeAt(rms, frameIdx) {
  if (!Array.isArray(rms) || rms.length === 0) return 0;
  const f = clamp(Math.round(frameIdx), 0, rms.length - 1);
  const fPrev = clamp(f - 1, 0, rms.length - 1);
  const fNext = clamp(f + 1, 0, rms.length - 1);
  return clamp((rms[fPrev] + 2 * rms[f] + rms[fNext]) / 4, 0, 1);
}

export function createCharacterPresenter25D(rootElement, config = {}) {
  const rig = config.rig || {};
  const selectors = rig.selectors || {};
  const fps = Number(config.fps || 30);
  const rms = (config.envelope && Array.isArray(config.envelope.rms)) ? config.envelope.rms : [];
  const events = Array.isArray(config.events) ? config.events.slice().sort((a, b) => a.start - b.start) : [];

  const wandLengthPx = Number(config.wandLengthPx || (rig.wand && rig.wand.length_px) || 240);
  const wandFixedLength = config.wandFixedLength !== false;
  const wandDirectionOnly = config.wandDirectionOnly !== false;
  const hideOnFinalCard = config.hideOnFinalCard !== false;

  const q = (sel, fallback) => rootElement ? rootElement.querySelector(sel || fallback) : null;
  const rigMode = rig.mode || "css";
  const professorEl = q(selectors.root, "#professor");
  const headEl = q(selectors.head, "#head");
  const torsoEl = q(selectors.torso, "#torso");
  const eyeEl = q(selectors.eye, "#eye");
  const pupilEl = q(selectors.pupil, "#pupil");
  const mouthEl = q(selectors.mouth, "#mouth");
  const armEl = q(selectors.arm, "#arm");
  const wandEl = q(selectors.wand, "#wand") || q("#pointer", "#wand");
  const eyelidList = Array.isArray(selectors.eyelids) ? selectors.eyelids : ["#eyelid-top", "#eyelid-bottom"];
  const eyelidEls = eyelidList.map((s) => rootElement ? rootElement.querySelector(s) : null).filter(Boolean);

  const originNorm = Array.isArray(rig.origin_norm)
    ? rig.origin_norm
    : Array.isArray(config.originNorm)
      ? config.originNorm
      : [0.16, 0.82];
  const armRestDeg = Number((rig.arm && rig.arm.rest_deg) ?? -18);
  const armMinDeg = Number((rig.arm && rig.arm.min_deg) ?? -75);
  const armMaxDeg = Number((rig.arm && rig.arm.max_deg) ?? 35);
  const viewport = Array.isArray(rig.viewport) ? rig.viewport : [1080, 1920];
  const baseY = Number(rig.base_y ?? 1360);
  const armPivot = Array.isArray(rig.arm && rig.arm.pivot) ? rig.arm.pivot : [230, 234];
  const wandPivot = Array.isArray(rig.wand && rig.wand.pivot) ? rig.wand.pivot : (rigMode === "svg_transform" ? [354, 180] : [180, 260]);
  const wandBaseLengthPx = Number((rig.wand && rig.wand.base_length_px) || 396);
  const wandNativeDeg = Number((rig.wand && rig.wand.native_deg) ?? 12.7);
  const headPivot = Array.isArray(rig.head && rig.head.pivot) ? rig.head.pivot : [150, 162];
  const headRestDeg = Number((rig.head && rig.head.rest_deg) ?? -13);
  const eyeCenterY = Number((rig.eye && rig.eye.center_y) ?? 107);
  const mouthPivot = Array.isArray(rig.mouth && rig.mouth.pivot) ? rig.mouth.pivot : [185, 184];

  if (rigMode !== "svg_transform" && wandEl && wandEl.tagName && wandEl.tagName.toLowerCase() === "line" && wandFixedLength) {
    const x1 = Number(wandEl.getAttribute("x1") || wandPivot[0]);
    const y1 = Number(wandEl.getAttribute("y1") || wandPivot[1]);
    wandEl.setAttribute("x2", String(x1 + wandLengthPx * 0.45));
    wandEl.setAttribute("y2", String(y1));
  }

  function activeEvent(t) {
    for (let i = 0; i < events.length; i += 1) {
      const ev = events[i];
      if (t >= ev.start && t < ev.end) return ev;
    }
    return null;
  }

  function seek(localSeconds, globalFrame = 0, endCardStartFrame = null) {
    if (!rootElement) return;
    const t = Math.max(0, Number(localSeconds || 0));
    const gf = Math.max(0, Math.round(Number(globalFrame || 0)));

    let cardAlpha = 1;
    if (hideOnFinalCard && endCardStartFrame !== null && Number.isFinite(Number(endCardStartFrame))) {
      const fadeStart = Number(endCardStartFrame) - 6;
      if (gf >= Number(endCardStartFrame)) {
        cardAlpha = 0;
      } else if (gf > fadeStart) {
        cardAlpha = clamp(1 - (gf - fadeStart) / 6, 0, 1);
      }
    }
    rootElement.style.opacity = String(cardAlpha);
    if (cardAlpha <= 0) return;

    const amp = envelopeAt(rms, gf);
    const ev = activeEvent(t);
    let pointStrength = 0;
    if (ev && ev.action !== "idle" && Array.isArray(ev.target_xy) && ev.target_xy.length >= 2) {
      const span = Math.max(0.2, ev.end - ev.start);
      const enter = easeInOutCubic((t - ev.start) / Math.min(0.35, span * 0.3));
      const exit = easeInOutCubic((ev.end - t) / Math.min(0.35, span * 0.3));
      pointStrength = Math.min(enter, exit);
    }

    const cycleIdx = Math.floor(t / 3.6);
    const cycleOffset = t - cycleIdx * 3.6;
    const blinkMoment = 1.4 + hash01(cycleIdx + 1) * 1.6;
    const blinkDist = Math.abs(cycleOffset - blinkMoment);
    const blinkAmount = blinkDist < 0.09 ? 1 - blinkDist / 0.09 : 0;

    if (rigMode === "svg_transform") {
      const breath = Math.sin(2.7 * t) * 3;
      const restX = viewport[0] * 0.48;
      const restY = viewport[1] * 0.54;
      const tgtX = (pointStrength > 0 && ev)
        ? restX + (Number(ev.target_xy[0]) * viewport[0] - restX) * pointStrength
        : restX + Math.sin(t * 1.2) * 18;
      const tgtY = (pointStrength > 0 && ev)
        ? restY + (Number(ev.target_xy[1]) * viewport[1] - restY) * pointStrength
        : restY + Math.cos(t * 1.4) * 12;

      const lift = -clamp((1153 - tgtY) * 0.036, -8, 13) + 1.15 * Math.sin(t * 4);
      const liftRad = (lift * Math.PI) / 180;
      const co = Math.cos(liftRad);
      const si = Math.sin(liftRad);
      const dx = tgtX - armPivot[0];
      const dy = tgtY - baseY - armPivot[1] - breath;
      const hx = dx * co + dy * si - (wandPivot[0] - armPivot[0]);
      const hy = dy * co - dx * si - (wandPivot[1] - armPivot[1]);
      const theta = (Math.atan2(hx, -hy) * 180) / Math.PI - wandNativeDeg;
      const wandScale = wandFixedLength
        ? clamp(wandLengthPx / Math.max(1, wandBaseLengthPx), 0.35, 0.95)
        : clamp(Math.hypot(hx, hy) / Math.max(1, wandBaseLengthPx), 0.57, 1.46);
      const gaze = Math.atan2(tgtX - 180, Math.max(80, 1460 - tgtY));
      const blinkScaleY = 1 - blinkAmount * 0.93;

      if (professorEl) {
        professorEl.setAttribute("transform", `translate(0 ${(baseY + breath).toFixed(2)})`);
      }
      if (armEl) {
        armEl.setAttribute("transform", `rotate(${lift.toFixed(2)} ${armPivot[0]} ${armPivot[1]})`);
      }
      if (wandEl) {
        wandEl.setAttribute(
          "transform",
          `translate(${wandPivot[0]} ${wandPivot[1]}) rotate(${theta.toFixed(2)}) scale(${wandScale.toFixed(4)}) translate(${-wandPivot[0]} ${-wandPivot[1]})`,
        );
        if (wandDirectionOnly) {
          wandEl.setAttribute("data-fixed-length", String(wandFixedLength));
          wandEl.setAttribute("data-wand-length-px", String(wandLengthPx));
        }
      }
      if (headEl) {
        const headRot = headRestDeg + 7 * (gaze - 0.65) + 1.6 * Math.sin(t * 3.7) + amp * 2;
        headEl.setAttribute("transform", `rotate(${headRot.toFixed(2)} ${headPivot[0]} ${headPivot[1]})`);
      }
      if (pupilEl) {
        pupilEl.setAttribute("transform", `translate(${((gaze - 0.65) * 9).toFixed(2)} ${((gaze - 0.65) * 12).toFixed(2)})`);
      }
      if (eyeEl) {
        eyeEl.setAttribute("transform", `translate(0 ${eyeCenterY}) scale(1 ${blinkScaleY.toFixed(3)}) translate(0 ${-eyeCenterY})`);
      }
      if (mouthEl) {
        const sx = 1 - 0.21 * amp;
        const sy = 0.16 + 1.07 * amp;
        mouthEl.setAttribute(
          "transform",
          `translate(${mouthPivot[0]} ${mouthPivot[1]}) scale(${sx.toFixed(3)} ${sy.toFixed(3)}) translate(${-mouthPivot[0]} ${-mouthPivot[1]})`,
        );
      }
      return;
    }

    const breathY = Math.sin(t * 2.1) * 2.4;
    if (torsoEl) {
      torsoEl.style.transform = `translateY(${breathY.toFixed(2)}px)`;
    }

    const headBob = Math.sin(t * 3.4) * (1.2 + amp * 2.6);
    let targetAngleDeg = armRestDeg;
    let lookX = 0;
    let lookY = 0;

    if (pointStrength > 0 && ev) {
      const dx = Number(ev.target_xy[0]) - originNorm[0];
      const dy = Number(ev.target_xy[1]) - originNorm[1];
      const rawDeg = (Math.atan2(dy, Math.max(0.05, dx)) * 180) / Math.PI;
      const clampedDeg = clamp(rawDeg, armMinDeg, armMaxDeg);
      targetAngleDeg = armRestDeg + (clampedDeg - armRestDeg) * pointStrength;
      lookX = clamp(dx * 10, -5, 6) * pointStrength;
      lookY = clamp(dy * 8, -5, 5) * pointStrength;
    } else {
      targetAngleDeg = armRestDeg + Math.sin(t * 1.4) * 2.5;
    }

    if (headEl) {
      const tilt = (pointStrength * -3.5) + Math.sin(t * 1.7) * 1.5;
      headEl.style.transformOrigin = "50% 65%";
      headEl.style.transform = `translateY(${headBob.toFixed(2)}px) rotate(${tilt.toFixed(2)}deg)`;
    }

    if (mouthEl) {
      const mouthScale = 0.25 + amp * 1.45;
      mouthEl.style.transformOrigin = "center";
      mouthEl.style.transform = `scaleY(${mouthScale.toFixed(3)})`;
    }

    if (pupilEl) {
      pupilEl.style.transform = `translate(${lookX.toFixed(2)}px, ${lookY.toFixed(2)}px)`;
    }

    for (let i = 0; i < eyelidEls.length; i += 1) {
      eyelidEls[i].style.transformOrigin = "center";
      eyelidEls[i].style.transform = `scaleY(${(0.05 + blinkAmount * 0.95).toFixed(3)})`;
    }

    if (armEl) {
      armEl.style.transformOrigin = `${wandPivot[0]}px ${wandPivot[1]}px`;
      armEl.style.transform = `rotate(${targetAngleDeg.toFixed(2)}deg)`;
    }
    if (wandEl && wandDirectionOnly) {
      wandEl.setAttribute("data-fixed-length", String(wandFixedLength));
      wandEl.setAttribute("data-wand-length-px", String(wandLengthPx));
    }
  }

  return {
    seek,
    fps,
    wandLengthPx,
    dispose() {},
  };
}
