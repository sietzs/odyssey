"use client";

import { useEffect, useRef } from "react";

type RGB = [number, number, number];
type PaletteKey = {
  t: number;
  name: string;
  skyTop: RGB;
  skyHor: RGB;
  sun: RGB;
  glow: RGB;
  wFar: RGB;
  wNear: RGB;
  foam: RGB;
  glit: number;
  star: number;
};

const KEYS: PaletteKey[] = [
  { t: 0, name: "DAWN WATCH", skyTop: [38, 44, 86], skyHor: [247, 176, 128], sun: [255, 238, 206], glow: [255, 178, 120], wFar: [176, 150, 150], wNear: [34, 62, 84], foam: [255, 244, 234], glit: 0.7, star: 0 },
  { t: 0.28, name: "MORNING TIDE", skyTop: [64, 134, 206], skyHor: [188, 222, 236], sun: [255, 255, 246], glow: [255, 250, 224], wFar: [120, 186, 196], wNear: [20, 92, 114], foam: [255, 255, 255], glit: 0.5, star: 0 },
  { t: 0.5, name: "HIGH NOON", skyTop: [58, 142, 214], skyHor: [176, 216, 230], sun: [255, 255, 248], glow: [255, 252, 232], wFar: [96, 178, 188], wNear: [16, 96, 120], foam: [255, 255, 255], glit: 0.45, star: 0 },
  { t: 0.68, name: "GOLDEN PASSAGE", skyTop: [74, 92, 156], skyHor: [255, 202, 120], sun: [255, 236, 194], glow: [255, 168, 92], wFar: [206, 164, 118], wNear: [34, 78, 98], foam: [255, 244, 228], glit: 0.95, star: 0 },
  { t: 0.84, name: "SUNSET REACH", skyTop: [48, 38, 86], skyHor: [255, 108, 68], sun: [255, 206, 148], glow: [255, 92, 58], wFar: [188, 98, 84], wNear: [30, 42, 72], foam: [255, 222, 200], glit: 1, star: 0.15 },
  { t: 1, name: "MOONLIT VOYAGE", skyTop: [8, 12, 30], skyHor: [34, 44, 82], sun: [228, 234, 255], glow: [140, 164, 216], wFar: [28, 42, 76], wNear: [6, 16, 32], foam: [196, 208, 234], glit: 0.55, star: 1 },
];

const lerp = (a: number, b: number, amount: number) => a + (b - a) * amount;
const lerpRgb = (a: RGB, b: RGB, amount: number): RGB => [
  lerp(a[0], b[0], amount),
  lerp(a[1], b[1], amount),
  lerp(a[2], b[2], amount),
];
const rgba = (color: RGB, alpha = 1) =>
  `rgba(${color[0] | 0},${color[1] | 0},${color[2] | 0},${alpha})`;

function paletteAt(time: number) {
  let index = 0;
  while (index < KEYS.length - 1 && time > KEYS[index + 1].t) index += 1;
  const from = KEYS[index];
  const to = KEYS[Math.min(index + 1, KEYS.length - 1)];
  const amount = Math.max(0, Math.min(1, (time - from.t) / (to.t - from.t || 1)));
  return {
    name: amount < 0.5 ? from.name : to.name,
    skyTop: lerpRgb(from.skyTop, to.skyTop, amount),
    skyHor: lerpRgb(from.skyHor, to.skyHor, amount),
    sun: lerpRgb(from.sun, to.sun, amount),
    glow: lerpRgb(from.glow, to.glow, amount),
    wFar: lerpRgb(from.wFar, to.wFar, amount),
    wNear: lerpRgb(from.wNear, to.wNear, amount),
    foam: lerpRgb(from.foam, to.foam, amount),
    glit: lerp(from.glit, to.glit, amount),
    star: lerp(from.star, to.star, amount),
  };
}

export function oceanMood(time: number) {
  return paletteAt(time).name;
}

function celestialAt(minutes: number) {
  const daylight = minutes >= 360 && minutes <= 1080;
  const phase = daylight ? (minutes - 360) / 720 : (minutes > 1080 ? minutes - 1080 : minutes + 360) / 720;
  return {
    body: daylight ? "sun" : "moon",
    x: 0.1 + phase * 0.8,
    height: 0.08 + Math.sin(phase * Math.PI) * 0.72,
  };
}

export function OceanBackdrop({ timeOfDay, clockMinutes }: { timeOfDay: number; clockMinutes: number }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const timeRef = useRef(timeOfDay);
  const clockRef = useRef(clockMinutes);
  timeRef.current = timeOfDay;
  clockRef.current = clockMinutes;

  useEffect(() => {
    const canvas = canvasRef.current;
    const context = canvas?.getContext("2d");
    if (!canvas || !context) return;

    let width = 0;
    let height = 0;
    let horizon = 0;
    let oceanHeight = 0;
    let animation = 0;
    let elapsed = 0;
    const stars = Array.from({ length: 140 }, () => ({
      x: Math.random(),
      y: Math.random() * 0.4,
      radius: Math.random() * 1.2 + 0.3,
      twinkle: Math.random() * Math.PI * 2,
    }));
    const clouds = Array.from({ length: 5 }, () => ({
      x: Math.random(),
      y: 0.08 + Math.random() * 0.18,
      width: 0.18 + Math.random() * 0.22,
      speed: 0.000015 + Math.random() * 0.00002,
    }));
    const birds = Array.from({ length: 4 }, () => ({
      x: Math.random(),
      y: 0.15 + Math.random() * 0.18,
      speed: 0.00004 + Math.random() * 0.00004,
      size: 8 + Math.random() * 6,
      flap: Math.random() * Math.PI * 2,
    }));

    const resize = () => {
      const ratio = Math.min(window.devicePixelRatio || 1, 2);
      width = window.innerWidth;
      height = window.innerHeight;
      canvas.width = width * ratio;
      canvas.height = height * ratio;
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
      context.setTransform(ratio, 0, 0, ratio, 0, 0);
      horizon = height * 0.42;
      oceanHeight = height - horizon;
    };

    const draw = () => {
      elapsed += 0.016;
      const palette = paletteAt(timeRef.current);
      const celestial = celestialAt(clockRef.current);
      const sunX = width * celestial.x;
      const sunY = horizon - celestial.height * horizon;

      const sky = context.createLinearGradient(0, 0, 0, horizon + oceanHeight * 0.1);
      sky.addColorStop(0, rgba(palette.skyTop));
      sky.addColorStop(0.7, rgba(lerpRgb(palette.skyTop, palette.skyHor, 0.55)));
      sky.addColorStop(1, rgba(palette.skyHor));
      context.fillStyle = sky;
      context.fillRect(0, 0, width, horizon + 2);

      if (palette.star > 0.01) {
        for (const star of stars) {
          const twinkle = 0.5 + 0.5 * Math.sin(elapsed * 2 + star.twinkle);
          context.fillStyle = rgba([255, 255, 255], palette.star * twinkle * 0.9);
          context.beginPath();
          context.arc(star.x * width, star.y * horizon, star.radius, 0, Math.PI * 2);
          context.fill();
        }
      }

      const glowRadius = Math.min(width, height) * 0.5;
      const glow = context.createRadialGradient(sunX, sunY, 0, sunX, sunY, glowRadius);
      glow.addColorStop(0, rgba(palette.glow, 0.55));
      glow.addColorStop(0.25, rgba(palette.glow, 0.22));
      glow.addColorStop(1, rgba(palette.glow, 0));
      context.fillStyle = glow;
      context.fillRect(0, 0, width, horizon + oceanHeight * 0.4);

      const sunRadius = Math.min(width, height) * 0.045;
      const disc = context.createRadialGradient(sunX, sunY, 0, sunX, sunY, sunRadius);
      disc.addColorStop(0, rgba(palette.sun));
      disc.addColorStop(0.7, rgba(palette.sun, 0.95));
      disc.addColorStop(1, rgba(palette.sun, 0.2));
      context.fillStyle = disc;
      context.beginPath();
      context.arc(sunX, sunY, sunRadius, 0, Math.PI * 2);
      context.fill();

      for (const cloud of clouds) {
        cloud.x += cloud.speed;
        if (cloud.x > 1.3) cloud.x = -0.3;
        const x = cloud.x * width;
        const y = cloud.y * horizon;
        const cloudWidth = cloud.width * width;
        context.fillStyle = rgba(lerpRgb(palette.skyHor, [255, 255, 255], 0.25), 0.16);
        for (let part = 0; part < 4; part += 1) {
          context.beginPath();
          context.ellipse(x + part * cloudWidth * 0.22, y + Math.sin(part) * 6, cloudWidth * (0.3 - part * 0.04), cloudWidth * 0.06, 0, 0, Math.PI * 2);
          context.fill();
        }
      }

      for (const bird of birds) {
        bird.x += bird.speed;
        bird.flap += 0.15;
        if (bird.x > 1.2) {
          bird.x = -0.2;
          bird.y = 0.15 + Math.random() * 0.18;
        }
        const x = bird.x * width;
        const y = bird.y * horizon;
        const wing = Math.sin(bird.flap) * bird.size * 0.5;
        context.strokeStyle = rgba(lerpRgb(palette.skyTop, [0, 0, 0], 0.3), 0.5);
        context.lineWidth = 1.5;
        context.beginPath();
        context.moveTo(x - bird.size, y + wing);
        context.quadraticCurveTo(x, y - bird.size * 0.3, x, y);
        context.quadraticCurveTo(x, y - bird.size * 0.3, x + bird.size, y + wing);
        context.stroke();
      }

      const haze = context.createLinearGradient(0, horizon - 40, 0, horizon + 40);
      haze.addColorStop(0, rgba(palette.skyHor, 0));
      haze.addColorStop(0.5, rgba(palette.skyHor, 0.45));
      haze.addColorStop(1, rgba(palette.wFar, 0));
      context.fillStyle = haze;
      context.fillRect(0, horizon - 40, width, 80);

      for (let index = 0; index < 26; index += 1) {
        const depth = index / 25;
        const top = horizon + Math.pow(depth, 1.9) * oceanHeight;
        const amplitude = lerp(0.6, 30, depth);
        const wavelength = lerp(46, 340, depth);
        const phase = elapsed * lerp(0.25, 0.9, depth) + index * 0.9;
        const color = lerpRgb(palette.wFar, palette.wNear, depth);
        context.beginPath();
        context.moveTo(0, height);
        context.lineTo(0, top + Math.sin(phase) * amplitude);
        for (let x = 0; x <= width; x += 6) {
          const y = top + Math.sin(x / wavelength + phase) * amplitude + Math.sin(x / (wavelength * 0.4) + phase * 1.6) * amplitude * 0.3;
          context.lineTo(x, y);
        }
        context.lineTo(width, height);
        context.closePath();
        context.fillStyle = rgba(color);
        context.fill();
        context.lineWidth = lerp(0.6, 2.2, depth);
        context.beginPath();
        for (let x = 0; x <= width; x += 6) {
          const y = top + Math.sin(x / wavelength + phase) * amplitude + Math.sin(x / (wavelength * 0.4) + phase * 1.6) * amplitude * 0.3;
          if (x) context.lineTo(x, y);
          else context.moveTo(x, y);
        }
        context.strokeStyle = rgba(lerpRgb(color, palette.sun, 0.55), lerp(0.05, 0.3, depth));
        context.stroke();
      }

      for (let index = 0; index < 220; index += 1) {
        const depth = Math.random();
        const y = horizon + Math.pow(depth, 1.5) * oceanHeight;
        const spread = lerp(6, width * 0.3, depth);
        const x = sunX + (Math.random() - 0.5) * 2 * spread;
        const fade = 1 - Math.min(1, Math.abs(x - sunX) / (spread + 1));
        const alpha = fade * fade * (0.25 + Math.random() * 0.75) * palette.glit * (1 - depth * 0.25);
        if (alpha < 0.02) continue;
        context.fillStyle = rgba(palette.sun, alpha * 0.85);
        context.fillRect(x, y, 1 + Math.random() * (2 + depth * 4), 1 + depth);
      }

      const vignette = context.createRadialGradient(width / 2, height * 0.55, height * 0.25, width / 2, height * 0.55, height * 0.9);
      vignette.addColorStop(0, "rgba(0,0,0,0)");
      vignette.addColorStop(1, "rgba(0,0,8,.48)");
      context.fillStyle = vignette;
      context.fillRect(0, 0, width, height);
      animation = window.requestAnimationFrame(draw);
    };

    resize();
    window.addEventListener("resize", resize);
    animation = window.requestAnimationFrame(draw);
    return () => {
      window.cancelAnimationFrame(animation);
      window.removeEventListener("resize", resize);
    };
  }, []);

  const celestial = celestialAt(clockMinutes);
  return <canvas ref={canvasRef} className="ocean-canvas" data-time-of-day={timeOfDay.toFixed(4)} data-celestial-body={celestial.body} data-celestial-x={celestial.x.toFixed(4)} data-celestial-height={celestial.height.toFixed(4)} aria-hidden="true" />;
}
