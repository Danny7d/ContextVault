"use client";

import { useEffect, useRef } from "react";

const CELL = 4; // CSS pixels per simulation cell

/**
 * Pond ripple — the page surface behaves like still water.
 * Pointer motion and clicks send waves across a 2D height-field simulation.
 * Purely decorative; canvas ignores pointer events (listeners on window).
 */
export function PondRipple() {
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = ref.current;
    const ctx = canvas?.getContext("2d", { alpha: true });
    if (!canvas || !ctx) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

    let cols = 0;
    let rows = 0;
    let current = new Float32Array(0);
    let previous = new Float32Array(0);
    let image: ImageData;
    let frame = 0;
    let lastDrop = 0;

    const resize = () => {
      cols = Math.ceil(window.innerWidth / CELL) + 2;
      rows = Math.ceil(window.innerHeight / CELL) + 2;
      canvas.width = cols;
      canvas.height = rows;
      current = new Float32Array(cols * rows);
      previous = new Float32Array(cols * rows);
      image = ctx.createImageData(cols, rows);
      // Subtle ambient stillness so the surface is never pure empty.
      for (let i = 0; i < previous.length; i++) previous[i] = 0;
    };

    const drop = (clientX: number, clientY: number, strength: number) => {
      const x = Math.round(clientX / CELL);
      const y = Math.round(clientY / CELL);
      const radius = strength > 2 ? 4 : 3;
      for (let dy = -radius; dy <= radius; dy++) {
        for (let dx = -radius; dx <= radius; dx++) {
          const px = x + dx;
          const py = y + dy;
          if (px < 1 || py < 1 || px >= cols - 1 || py >= rows - 1) continue;
          const dist = Math.hypot(dx, dy);
          if (dist > radius) continue;
          const falloff = Math.max(0, 1 - dist / radius);
          previous[py * cols + px] += strength * falloff * falloff;
        }
      }
    };

    const onMove = (event: PointerEvent) => {
      const now = performance.now();
      // Throttle gentle trail drops so the sim stays smooth.
      if (now - lastDrop < 16) return;
      lastDrop = now;
      drop(event.clientX, event.clientY, 1.1);
    };

    const onDown = (event: PointerEvent) => {
      drop(event.clientX, event.clientY, 5.5);
    };

    const draw = () => {
      const data = image.data;
      const damping = 0.985;

      for (let y = 1; y < rows - 1; y++) {
        for (let x = 1; x < cols - 1; x++) {
          const i = y * cols + x;
          // Classical 2D wave equation discrete step.
          current[i] =
            ((previous[i - 1] +
              previous[i + 1] +
              previous[i - cols] +
              previous[i + cols]) /
              2 -
              current[i]) *
            damping;

          // Shade by surface slope for a lit water look.
          const sx = current[i - 1] - current[i + 1];
          const sy = current[i - cols] - current[i + cols];
          const slope = sx + sy;
          const intensity = Math.min(1, Math.abs(slope) * 2.4);

          const o = i * 4;
          if (slope >= 0) {
            // Highlight side — bright teal
            data[o] = 94;
            data[o + 1] = 234;
            data[o + 2] = 212;
            data[o + 3] = Math.floor(40 + intensity * 140);
          } else {
            // Shadow side — deep cyan
            data[o] = 8;
            data[o + 1] = 100;
            data[o + 2] = 120;
            data[o + 3] = Math.floor(35 + intensity * 130);
          }
        }
      }

      ctx.putImageData(image, 0, 0);
      const swap = previous;
      previous = current;
      current = swap;
      frame = requestAnimationFrame(draw);
    };

    resize();
    // One soft center pulse on mount so the effect is noticeable immediately.
    drop(window.innerWidth * 0.5, window.innerHeight * 0.4, 3);

    window.addEventListener("resize", resize);
    window.addEventListener("pointermove", onMove, { passive: true });
    window.addEventListener("pointerdown", onDown);
    frame = requestAnimationFrame(draw);

    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("resize", resize);
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerdown", onDown);
    };
  }, []);

  return (
    <canvas
      ref={ref}
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 -z-10 h-full w-full"
      style={{ imageRendering: "pixelated" }}
    />
  );
}
