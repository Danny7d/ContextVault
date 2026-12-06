"use client";

import { useEffect, useRef } from "react";

/**
 * Pour scroll — the viewport fills like a glass as you scroll.
 * Liquid level tracks scroll progress; faster scrolling adds wave energy.
 * Purely decorative; does not capture pointer events.
 */
export function PourScroll() {
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = ref.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;

    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    let width = 0;
    let height = 0;
    let level = 0;
    let slosh = 0;
    let lastY = window.scrollY;
    let frame = 0;

    const resize = () => {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      width = canvas.clientWidth;
      height = canvas.clientHeight;
      canvas.width = Math.max(1, Math.floor(width * dpr));
      canvas.height = Math.max(1, Math.floor(height * dpr));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };

    const wavePath = (top: number, amp: number, phase: number, freq: number) => {
      ctx.beginPath();
      ctx.moveTo(0, height + 2);
      ctx.lineTo(0, top);
      for (let x = 0; x <= width + 12; x += 6) {
        const y =
          top +
          Math.sin(x * freq + phase) * amp +
          Math.sin(x * freq * 1.7 + phase * 1.3) * amp * 0.35;
        ctx.lineTo(x, y);
      }
      ctx.lineTo(width + 12, height + 2);
      ctx.closePath();
    };

    const draw = (time: number) => {
      const max = document.documentElement.scrollHeight - window.innerHeight;
      const target = max > 0 ? Math.min(1, Math.max(0, window.scrollY / max)) : 0;
      level = still ? target : level + (target - level) * 0.07;

      const delta = Math.abs(window.scrollY - lastY);
      slosh = Math.min(28, still ? 0 : slosh * 0.92 + delta * 0.06);
      lastY = window.scrollY;

      ctx.clearRect(0, 0, width, height);

      if (level > 0.004) {
        const amp = still ? 3 : 8 + slosh;
        const t = still ? 0 : time / 1000;
        // Fill height includes wave headroom so liquid reaches the top near full scroll.
        const fill = level * (height + amp * 3);
        const top = height - fill + amp;

        // Deep body
        wavePath(top + 14, amp * 0.55, t * 1.1 + 1, 0.009);
        ctx.fillStyle = "rgba(15, 118, 110, 0.22)";
        ctx.fill();

        // Mid layer
        wavePath(top + 6, amp * 0.75, -t * 1.8 + 0.5, 0.011);
        ctx.fillStyle = "rgba(13, 148, 136, 0.2)";
        ctx.fill();

        // Surface layer
        wavePath(top, amp, t * 2.2, 0.013);
        const grad = ctx.createLinearGradient(0, top - amp, 0, height);
        grad.addColorStop(0, "rgba(45, 212, 191, 0.28)");
        grad.addColorStop(0.35, "rgba(8, 145, 178, 0.18)");
        grad.addColorStop(1, "rgba(8, 47, 73, 0.12)");
        ctx.fillStyle = grad;
        ctx.fill();

        // Thin bright crest line along the surface
        if (!still) {
          ctx.beginPath();
          for (let x = 0; x <= width + 12; x += 6) {
            const y =
              top +
              Math.sin(x * 0.013 + t * 2.2) * amp +
              Math.sin(x * 0.022 + t * 2.9) * amp * 0.35;
            if (x === 0) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
          }
          ctx.strokeStyle = "rgba(153, 246, 228, 0.35)";
          ctx.lineWidth = 1.25;
          ctx.stroke();
        }
      }

      frame = requestAnimationFrame(draw);
    };

    resize();
    window.addEventListener("resize", resize);
    frame = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("resize", resize);
    };
  }, []);

  return (
    <canvas
      ref={ref}
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 z-40 h-full w-full"
    />
  );
}
