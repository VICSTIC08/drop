import { useEffect, useRef, useState } from "react";

// A grid of small shapes drawn on a canvas: 100 units, or 1,000 buyers. A canvas
// redraws a thousand shapes sixty times a second without trouble, where a
// thousand separate HTML elements would not.

type Props = {
  count: number;
  /** A fixed number of columns, or leave out and give `cell` to fit as many as possible. */
  cols?: number;
  /** A fixed cell size in pixels. Without it, cells grow to fill the width. */
  cell?: number;
  maxCell?: number;
  gapRatio?: number;
  draw: (ctx: CanvasRenderingContext2D, index: number, x: number, y: number, size: number) => void;
  onHover?: (index: number | null, clientX: number, clientY: number) => void;
  label: string;
};

export function DotGrid({
  count,
  cols,
  cell,
  maxCell = 48,
  gapRatio = 0.14,
  draw,
  onHover,
  label,
}: Props) {
  const box = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [width, setWidth] = useState(0);

  useEffect(() => {
    const element = box.current;
    if (!element) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  let columns: number;
  let size: number;
  let gap: number;
  if (cell) {
    gap = Math.max(1, Math.round(cell * gapRatio));
    size = cell;
    columns = Math.max(1, Math.floor((width + gap) / (cell + gap)));
  } else {
    columns = cols ?? 10;
    size = Math.min(maxCell, width / (columns + (columns - 1) * gapRatio));
    gap = size * gapRatio;
  }
  const rows = Math.ceil(count / columns);
  const height = rows > 0 ? rows * size + (rows - 1) * gap : 0;
  const gridWidth = columns * size + (columns - 1) * gap;

  // No dependency list: redraw after every render, which is every animation frame.
  useEffect(() => {
    const element = canvas.current;
    if (!element || width === 0) return;
    const ratio = window.devicePixelRatio || 1;
    element.width = Math.ceil(gridWidth * ratio);
    element.height = Math.ceil(height * ratio);
    const ctx = element.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, gridWidth, height);
    for (let index = 0; index < count; index += 1) {
      const x = (index % columns) * (size + gap);
      const y = Math.floor(index / columns) * (size + gap);
      draw(ctx, index, x, y, size);
    }
  });

  function hover(event: React.PointerEvent<HTMLCanvasElement>) {
    if (!onHover) return;
    const rect = event.currentTarget.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    const column = Math.floor(x / (size + gap));
    const row = Math.floor(y / (size + gap));
    const index = row * columns + column;
    const inside =
      column < columns && x - column * (size + gap) <= size && y - row * (size + gap) <= size;
    onHover(inside && index < count ? index : null, event.clientX, event.clientY);
  }

  return (
    <div ref={box} className="dot-grid">
      <canvas
        ref={canvas}
        role="img"
        aria-label={label}
        style={{ width: gridWidth, height }}
        onPointerMove={hover}
        onPointerLeave={(event) => onHover?.(null, event.clientX, event.clientY)}
      />
    </div>
  );
}

export function roundRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
) {
  ctx.beginPath();
  if (ctx.roundRect) ctx.roundRect(x, y, w, h, r);
  else ctx.rect(x, y, w, h);
}
