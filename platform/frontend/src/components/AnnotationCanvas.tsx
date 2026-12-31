import { useEffect, useRef } from "react";
import OpenSeadragon from "openseadragon";
import { getToken } from "../lib/api";
import { npyMaskToRgba, parseNpyMask } from "../lib/npyMask";

export type ToolMode =
  | "draw"
  | "erase"
  | "select"
  | "branch"
  | "soma"
  | "coverage"
  | "box"
  | "point";

type Props = {
  editorControls?: boolean;
  /** Left-drag paints a filled freehand mask, Cellpose-style. Right-drag pans. */
  brushPaint?: boolean;
  brushRadius?: number;
  /** Cellpose GUI pointers: left-drag pans, right-click traces a 2 px outline. */
  cellposeControls?: boolean;
  measuring?: boolean;
  rulerPoints?: {x: number; y: number}[];
  onMeasure?: (point: {x: number; y: number}) => void;
  onDeleteAt?: (point: {x: number; y: number}, maskHit: boolean, cellId?: string | null) => void;
  onMergeAt?: (point: {x: number; y: number}, cellId: string | null) => void;
  onMaskArea?: (area: number) => void;
  planeId: string;
  /** Optional static image (Model-2 cell crop). When set, skips WSI pyramid tiles. */
  imageUrl?: string;
  boxes?: {
    id: string;
    xyxy: number[];
    target_xy?: number[];
    color?: string;
  }[];
  selectedBoxId?: string;
  onBoxComplete?: (xyxy: number[]) => void;
  onPoint?: (point: number[]) => void;
  onBoxSelect?: (id: string) => void;
  quickBoxes?: boolean;
  /** Stage-1 boxes have no soma/target point: hide the cross and its drag handle. */
  hideTargets?: boolean;
  onBoxDrawStart?: () => void;
  onBoxChange?: (id: string, bounds: number[], target: number[]) => void;
  branchRadius?: number;
  readOnly?: boolean;
  syncView?: { x: number; y: number; width: number; height: number } | null;
  onViewport?: (view: {
    x: number;
    y: number;
    width: number;
    height: number;
  }) => void;
  width: number;
  height: number;
  levels: number;
  mode: ToolMode;
  showMasks: boolean;
  showOutlines: boolean;
  fillOpacity: number;
  cells: any[];
  coverage?: any[];
  selectedIds: string[];
  onSelect: (ids: string[], additive: boolean) => void;
  onLoopComplete: (points: { x: number; y: number }[]) => void;
  onBranchComplete: (
    centerline: { x: number; y: number }[],
    radius: number,
  ) => void;
  region?: { x: number; y: number; width: number; height: number } | null;
};

function dist(a: { x: number; y: number }, b: { x: number; y: number }) {
  return Math.hypot(a.x - b.x, a.y - b.y);
}

function regionKey(region: Props["region"]) {
  return region
    ? [region.x, region.y, region.width, region.height].join(":")
    : "";
}

function fitRegion(viewer: OpenSeadragon.Viewer, region: Props["region"]) {
  if (region) {
    const { x, y, width, height } = region;
    viewer.viewport.fitBounds(
      viewer.viewport.imageToViewportRectangle(x, y, width, height),
      true,
    );
  } else {
    viewer.viewport.goHome(true);
  }
}

function regionHome(viewer: OpenSeadragon.Viewer, region: NonNullable<Props["region"]>) {
  return viewer.viewport.imageToViewportRectangle(
    region.x,
    region.y,
    region.width,
    region.height,
  );
}

/** Zoom that fits the work tile, matching OpenSeadragon fitBounds letterboxing. */
function minZoomForHome(viewer: OpenSeadragon.Viewer, home: OpenSeadragon.Rect) {
  const aspect = viewer.viewport.getAspectRatio();
  const fitWidth =
    home.width / home.height >= aspect ? home.width : home.height * aspect;
  return 1 / fitWidth;
}

/** Keep the current zoom and slide the view back inside the tile. Never changes zoom. */
function clampPanToWorkRegion(viewer: OpenSeadragon.Viewer, region: Props["region"]) {
  if (!region) {
    viewer.viewport.applyConstraints();
    return;
  }
  const vp = viewer.viewport;
  const home = regionHome(viewer, region);
  const bounds = vp.getBounds(true);
  const viewW = Math.min(bounds.width, home.width);
  const viewH = Math.min(bounds.height, home.height);
  const maxX = home.x + home.width - viewW;
  const maxY = home.y + home.height - viewH;
  const x =
    bounds.width <= home.width
      ? Math.min(Math.max(bounds.x, home.x), maxX)
      : home.x - (bounds.width - home.width) / 2;
  const y =
    bounds.height <= home.height
      ? Math.min(Math.max(bounds.y, home.y), maxY)
      : home.y - (bounds.height - home.height) / 2;
  if (Math.abs(x - bounds.x) > 1e-9 || Math.abs(y - bounds.y) > 1e-9) {
    vp.panTo(
      new OpenSeadragon.Point(x + bounds.width / 2, y + bounds.height / 2),
      true,
    );
  }
}

function panByInsideRegion(
  viewer: OpenSeadragon.Viewer,
  delta: OpenSeadragon.Point,
  region: Props["region"],
) {
  if (!region) {
    viewer.viewport.panBy(delta, true);
    viewer.viewport.applyConstraints();
    return;
  }
  const vp = viewer.viewport;
  const home = regionHome(viewer, region);
  const bounds = vp.getBounds(true);
  const viewW = Math.min(bounds.width, home.width);
  const viewH = Math.min(bounds.height, home.height);
  const maxX = home.x + home.width - viewW;
  const maxY = home.y + home.height - viewH;
  const nextX =
    bounds.width <= home.width
      ? Math.min(Math.max(bounds.x + delta.x, home.x), maxX)
      : home.x - (bounds.width - home.width) / 2;
  const nextY =
    bounds.height <= home.height
      ? Math.min(Math.max(bounds.y + delta.y, home.y), maxY)
      : home.y - (bounds.height - home.height) / 2;
  if (Math.abs(nextX - bounds.x) < 1e-9 && Math.abs(nextY - bounds.y) < 1e-9) return;
  vp.panTo(
    new OpenSeadragon.Point(nextX + bounds.width / 2, nextY + bounds.height / 2),
    true,
  );
}

function zoomByInsideRegion(
  viewer: OpenSeadragon.Viewer,
  factor: number,
  refPoint: OpenSeadragon.Point,
  region: Props["region"],
) {
  const vp = viewer.viewport;
  const current = vp.getZoom(true);
  let target = current * factor;
  if (region) {
    const minZoom = minZoomForHome(viewer, regionHome(viewer, region));
    if (factor < 1 && current <= minZoom + 1e-6) return;
    if (target <= minZoom + 1e-6) {
      fitRegion(viewer, region);
      return;
    }
  }
  const maxZoom = vp.getMaxZoom();
  if (target > maxZoom) target = maxZoom;
  if (Math.abs(target - current) < 1e-9) return;
  vp.zoomTo(target, refPoint, true);
  clampPanToWorkRegion(viewer, region);
}

function applyWorkClip(viewer: OpenSeadragon.Viewer, region: Props["region"]) {
  const item = viewer.world.getItemAt(0) as OpenSeadragon.TiledImage | undefined;
  if (!item?.setClip) return;
  if (region) {
    item.setClip(new OpenSeadragon.Rect(region.x, region.y, region.width, region.height));
  } else {
    item.setClip(null);
  }
}

export default function AnnotationCanvas(props: Props) {
  const hostRef = useRef<HTMLDivElement>(null);
  const overlayRef = useRef<HTMLCanvasElement>(null);
  const viewerRef = useRef<OpenSeadragon.Viewer | null>(null);
  const strokeRef = useRef<{ x: number; y: number }[] | null>(null);
  const branchRef = useRef<{ x: number; y: number }[] | null>(null);
  const boxStart = useRef<{ x: number; y: number } | null>(null);
  const maskCache = useRef(
    new Map<
      string,
      {
        key: string;
        fill: HTMLCanvasElement;
        outline: HTMLCanvasElement;
        pixels: Uint8ClampedArray;
        width: number;
      }
    >(),
  );
  const repaint = useRef<() => void>(() => {});
  const savedViewport = useRef<{ x: number; y: number; zoom: number } | null>(
    null,
  );
  const activeRegion = useRef("");
  const propsRef = useRef(props);
  propsRef.current = props;
  const workRegionKey = regionKey(props.region);

  useEffect(() => {
    if (!hostRef.current) return;
    overlayRef.current?.removeAttribute("data-ready");
    overlayRef.current?.removeAttribute("data-detail-ready");
    const token = getToken();
    const viewer = OpenSeadragon({
      element: hostRef.current,
      showNavigationControl: false,
      showNavigator: false,
      gestureSettingsMouse: { clickToZoom: false, dblClickToZoom: false },
      maxZoomPixelRatio: 4,
      visibilityRatio: 1,
      constrainDuringPan: true,
      // Snappier pan/zoom: no spring animation / tile blend while dragging.
      animationTime: 0,
      blendTime: 0,
      immediateRender: true,
      imageLoaderLimit: 6,
      crossOriginPolicy: "Anonymous",
      loadTilesWithAjax: true,
      ajaxHeaders: token ? { Authorization: `Bearer ${token}` } : {},
      tileSources: props.imageUrl
        ? ({
            type: "image",
            url: props.imageUrl,
            buildPyramid: false,
          } as any)
        : ({
            width: props.width,
            height: props.height,
            tileSize: 512,
            minLevel: props.quickBoxes && props.region ? Math.max(0,
              Math.ceil(Math.log2(Math.max(props.width, props.height))) -
              Math.max(0, Math.ceil(Math.log2(Math.max(props.region.width, props.region.height) / 512)))) : 0,
            maxLevel: Math.ceil(Math.log2(Math.max(props.width, props.height))),
            getTileUrl: (level: number, x: number, y: number) => {
              return `/api/planes/${props.planeId}/pyramid/${level}/${x}/${y}`;
            },
          } as any),
    });
    viewerRef.current = viewer;
    let frame = 0;
    let strokeLength = 0;
    let viewportBusy = false;
    let panRaf = 0;
    let panAccum = { x: 0, y: 0 };

    repaint.current = paintOverlay;
    const publishViewport = () => {
      if (!propsRef.current.onViewport) return;
      const bounds = viewer.viewport.viewportToImageRectangle(
        viewer.viewport.getBounds(),
      );
      propsRef.current.onViewport({
        x: bounds.x,
        y: bounds.y,
        width: bounds.width,
        height: bounds.height,
      });
    };
    // Paint often during pan/zoom; publish viewport only when motion settles
    // so Cascade neighbor sync does not re-render React every animation frame.
    const onRedraw = () => {
      paintOverlay();
    };
    viewer.addHandler("open", () => {
      overlayRef.current?.setAttribute("data-ready", "true");
      if (propsRef.current.imageUrl) {
        overlayRef.current?.setAttribute("data-detail-ready", "true");
      }
      const { region, syncView } = propsRef.current;
      const key = regionKey(region);
      const previous = savedViewport.current;
      applyWorkClip(viewer, region);
      if (syncView) {
        fitRegion(viewer, syncView);
      } else if (key !== activeRegion.current || !previous) {
        fitRegion(viewer, region);
      } else {
        viewer.viewport.panTo(
          viewer.viewport.imageToViewportCoordinates(previous.x, previous.y),
          true,
        );
        viewer.viewport.zoomTo(
          viewer.viewport.imageToViewportZoom(previous.zoom),
          undefined,
          true,
        );
      }
      clampPanToWorkRegion(viewer, region);
      activeRegion.current = key;
    });
    viewer.addHandler("animation", onRedraw);
    viewer.addHandler("open", () => {
      viewportBusy = false;
      onRedraw();
      publishViewport();
    });
    viewer.addHandler("animation-finish", () => {
      viewportBusy = false;
      onRedraw();
      publishViewport();
    });
    viewer.addHandler("tile-drawn", (event: any) => {
      if (
        event.tile?.level ===
        Math.ceil(Math.log2(Math.max(props.width, props.height)))
      )
        overlayRef.current?.setAttribute("data-detail-ready", "true");
    });

    const canvas = overlayRef.current!;
    let lastDrag: { x: number; y: number } | null = null;
    let gesture: {
      kind: string;
      id: string;
      start: { x: number; y: number };
      bounds: number[];
      target: number[];
      corner: number;
      preview: number[];
      nextTarget: number[];
    } | null = null;
    let skipClick = false;
    const gestureMove = (e: MouseEvent) => {
      if (!gesture) return;
      const p = imagePoint(e);
      if (!p) return;
      const g = gesture,
        dx = p.x - g.start.x,
        dy = p.y - g.start.y;
      let bounds = [...g.bounds],
        target = [...g.target];
      if (g.kind === "draw")
        bounds = [
          Math.min(g.start.x, p.x),
          Math.min(g.start.y, p.y),
          Math.max(g.start.x, p.x),
          Math.max(g.start.y, p.y),
        ];
      if (g.kind === "move") {
        const tx = Math.max(
          -bounds[0],
          Math.min(dx, propsRef.current.width - bounds[2]),
        );
        const ty = Math.max(
          -bounds[1],
          Math.min(dy, propsRef.current.height - bounds[3]),
        );
        bounds = [
          bounds[0] + tx,
          bounds[1] + ty,
          bounds[2] + tx,
          bounds[3] + ty,
        ];
        target = [target[0] + tx, target[1] + ty];
      }
      if (g.kind === "resize") {
        const right = g.corner === 1 || g.corner === 2,
          bottom = g.corner >= 2;
        bounds[right ? 2 : 0] = right
          ? Math.max(bounds[0] + 2, p.x)
          : Math.min(bounds[2] - 2, p.x);
        bounds[bottom ? 3 : 1] = bottom
          ? Math.max(bounds[1] + 2, p.y)
          : Math.min(bounds[3] - 2, p.y);
      }
      bounds = [
        Math.max(0, bounds[0]),
        Math.max(0, bounds[1]),
        Math.min(propsRef.current.width, bounds[2]),
        Math.min(propsRef.current.height, bounds[3]),
      ];
      if (g.kind === "target") target = [p.x, p.y];
      target = [
        Math.max(bounds[0], Math.min(target[0], bounds[2] - 0.01)),
        Math.max(bounds[1], Math.min(target[1], bounds[3] - 0.01)),
      ];
      g.preview = bounds;
      g.nextTarget = target;
      paintOverlay();
    };
    const gestureEnd = () => {
      if (!gesture) return;
      const g = gesture;
      gesture = null;
      skipClick =
        (g.kind === "draw" &&
          g.preview[2] - g.preview[0] > 2 &&
          g.preview[3] - g.preview[1] > 2) ||
        g.preview.some((v, i) => v !== g.bounds[i]) ||
        g.nextTarget.some((v, i) => v !== g.target[i]);
      if (g.kind === "draw") {
        if (g.preview[2] - g.preview[0] > 2 && g.preview[3] - g.preview[1] > 2)
          propsRef.current.onBoxComplete?.(g.preview);
      } else if (
        g.preview.some((v, i) => v !== g.bounds[i]) ||
        g.nextTarget.some((v, i) => v !== g.target[i])
      ) {
        propsRef.current.onBoxChange?.(g.id, g.preview, g.nextTarget);
      }
      paintOverlay();
    };
    let down = {x: 0, y: 0};
    let drawingDrag = false;
    const panStart = (e: MouseEvent) => {
      skipClick = false;
      const current = propsRef.current;
      down = {x:e.clientX, y:e.clientY};
      if (current.cellposeControls) {
        if (e.button === 0 && !e.ctrlKey && !e.altKey && !strokeRef.current)
          lastDrag = { x: e.clientX, y: e.clientY };
        return;
      }
      if (current.brushPaint && !current.measuring && !current.readOnly && !e.ctrlKey &&
          (current.mode === "draw" || current.mode === "erase") &&
          e.button === 0) {
        const point = imagePoint(e);
        if (point) {
          drawingDrag = true;
          strokeRef.current = [point];
          strokeLength = 0;
        }
        return;
      }
      if (current.editorControls && !current.measuring && !current.readOnly && !e.ctrlKey &&
          (current.mode === "draw" || current.mode === "erase") &&
          (e.button === 2 || (e.button === 0 && e.shiftKey))) {
        const point = imagePoint(e);
        if (point) {
          drawingDrag = true;
          strokeRef.current = [point];
          strokeLength = 0;
        }
        return;
      }
      // Box-tile pointer model (quickBoxes): left-drag always pans; Shift+left edits the
      // selected box; new boxes are created via right-click opposite corners only.
      const tilePointers = !!(current.editorControls && current.quickBoxes);
      if (
        tilePointers &&
        e.button === 0 &&
        e.shiftKey &&
        !e.ctrlKey &&
        !current.measuring &&
        !current.readOnly
      ) {
        const p = imagePoint(e);
        const box = current.boxes?.find((b) => b.id === current.selectedBoxId);
        if (p && box && current.onBoxChange) {
          const [x0, y0, x1, y1] = box.xyxy;
          const tolerance =
            10 /
            viewer.viewport.viewportToImageZoom(viewer.viewport.getZoom(true));
          const corners = [
            [x0, y0],
            [x1, y0],
            [x1, y1],
            [x0, y1],
          ];
          const corner = corners.findIndex(
            ([x, y]) => Math.hypot(x - p.x, y - p.y) < tolerance,
          );
          const target = box.target_xy || [(x0 + x1) / 2, (y0 + y1) / 2];
          const kind =
            corner >= 0
              ? "resize"
              : !current.hideTargets && Math.hypot(target[0] - p.x, target[1] - p.y) < tolerance
                ? "target"
                : p.x >= x0 && p.x <= x1 && p.y >= y0 && p.y <= y1
                  ? "move"
                  : "";
          if (kind) {
            gesture = {
              kind,
              id: box.id,
              start: p,
              bounds: [...box.xyxy],
              target: [...target],
              corner,
              preview: [...box.xyxy],
              nextTarget: [...target],
            };
            return;
          }
        }
      }
      // Legacy non-tile editors: left-drag draws in box mode; select mode edits without Shift.
      if (!tilePointers) {
        const boxDraw =
          current.mode === "box" && !current.measuring && !e.ctrlKey;
        const selectEdit =
          current.mode === "select" &&
          !e.ctrlKey &&
          !current.measuring;
        if (
          (boxDraw || selectEdit) &&
          e.button === 0 &&
          !current.readOnly &&
          (current.mode === "box" || current.mode === "select")
        ) {
          const p = imagePoint(e);
          if (p && current.mode === "box") {
            gesture = {
              kind: "draw",
              id: "draft",
              start: p,
              bounds: [p.x, p.y, p.x, p.y],
              target: [p.x, p.y],
              corner: 0,
              preview: [p.x, p.y, p.x, p.y],
              nextTarget: [p.x, p.y],
            };
            return;
          }
          const box = current.boxes?.find((b) => b.id === current.selectedBoxId);
          if (p && box && current.onBoxChange) {
            const [x0, y0, x1, y1] = box.xyxy;
            const tolerance =
              10 /
              viewer.viewport.viewportToImageZoom(viewer.viewport.getZoom(true));
            const corners = [
              [x0, y0],
              [x1, y0],
              [x1, y1],
              [x0, y1],
            ];
            const corner = corners.findIndex(
              ([x, y]) => Math.hypot(x - p.x, y - p.y) < tolerance,
            );
            const target = box.target_xy || [(x0 + x1) / 2, (y0 + y1) / 2];
            const kind =
              corner >= 0
                ? "resize"
                : !current.hideTargets && Math.hypot(target[0] - p.x, target[1] - p.y) < tolerance
                  ? "target"
                  : p.x >= x0 && p.x <= x1 && p.y >= y0 && p.y <= y1
                    ? "move"
                    : "";
            if (kind) {
              gesture = {
                kind,
                id: box.id,
                start: p,
                bounds: [...box.xyxy],
                target: [...target],
                corner,
                preview: [...box.xyxy],
                nextTarget: [...target],
              };
              return;
            }
          }
        }
      }
      if (current.brushPaint && e.button === 2) {
        lastDrag = { x: e.clientX, y: e.clientY };
        return;
      }
      if (e.button === 0 && !strokeRef.current && !branchRef.current)
        lastDrag = { x: e.clientX, y: e.clientY };
    };
    const panMove = (e: MouseEvent) => {
      if (propsRef.current.cellposeControls && lastDrag && (e.buttons & 1) && !strokeRef.current) {
        if (Math.hypot(e.clientX - down.x, e.clientY - down.y) >= 3) skipClick = true;
        const delta = viewer.viewport.deltaPointsFromPixels(
          new OpenSeadragon.Point(
            lastDrag.x - e.clientX,
            lastDrag.y - e.clientY,
          ),
        );
        panAccum.x += delta.x;
        panAccum.y += delta.y;
        lastDrag = { x: e.clientX, y: e.clientY };
        viewportBusy = true;
        if (!panRaf) {
          panRaf = requestAnimationFrame(() => {
            panRaf = 0;
            panByInsideRegion(
              viewer,
              new OpenSeadragon.Point(panAccum.x, panAccum.y),
              propsRef.current.region,
            );
            panAccum.x = 0;
            panAccum.y = 0;
          });
        }
        return;
      }
      if (lastDrag && (e.buttons & 1 || (propsRef.current.brushPaint && e.buttons & 2)) && !propsRef.current.cellposeControls) {
        if (Math.hypot(e.clientX - down.x, e.clientY - down.y) >= 3) skipClick = true;
        const delta = viewer.viewport.deltaPointsFromPixels(
          new OpenSeadragon.Point(
            lastDrag.x - e.clientX,
            lastDrag.y - e.clientY,
          ),
        );
        panAccum.x += delta.x;
        panAccum.y += delta.y;
        lastDrag = { x: e.clientX, y: e.clientY };
        viewportBusy = true;
        if (!panRaf) {
          panRaf = requestAnimationFrame(() => {
            panRaf = 0;
            panByInsideRegion(
              viewer,
              new OpenSeadragon.Point(panAccum.x, panAccum.y),
              propsRef.current.region,
            );
            panAccum.x = 0;
            panAccum.y = 0;
          });
        }
      }
    };
    const panEnd = () => {
      gestureEnd();
      lastDrag = null;
      if (panRaf) {
        cancelAnimationFrame(panRaf);
        panRaf = 0;
        if (panAccum.x || panAccum.y) {
          panByInsideRegion(
            viewer,
            new OpenSeadragon.Point(panAccum.x, panAccum.y),
            propsRef.current.region,
          );
          panAccum.x = 0;
          panAccum.y = 0;
        }
      }
      clampPanToWorkRegion(viewer, propsRef.current.region);
      viewportBusy = false;
      paintOverlay();
      publishViewport();
    };
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      e.stopPropagation();
      viewportBusy = true;
      const rect = canvas.getBoundingClientRect();
      const point = viewer.viewport.pointFromPixel(
        new OpenSeadragon.Point(e.clientX - rect.left, e.clientY - rect.top),
      );
      // Normalize Windows/trackpad deltas (pixels vs lines) so zoom steps feel usable.
      const dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaMode === 2 ? e.deltaY * rect.height : e.deltaY;
      zoomByInsideRegion(
        viewer,
        Math.exp(-dy * 0.0025),
        point,
        propsRef.current.region,
      );
      paintOverlay();
    };
    canvas.addEventListener("mousedown", panStart);
    window.addEventListener("mousemove", gestureMove);
    canvas.addEventListener("mousemove", panMove);
    window.addEventListener("mouseup", panEnd);
    canvas.addEventListener("wheel", wheel, { passive: false });
    const onContext = (e: MouseEvent) => {
      e.preventDefault();
      if (propsRef.current.readOnly || propsRef.current.measuring || e.ctrlKey) return;
      if (propsRef.current.brushPaint) return;
      if (propsRef.current.cellposeControls) {
        if (propsRef.current.readOnly) return;
        const point = imagePoint(e);
        if (!point) return;
        if (strokeRef.current && strokeRef.current.length >= 3) {
          const pts = strokeRef.current.slice();
          strokeRef.current = null;
          propsRef.current.onLoopComplete(pts);
        } else if (strokeRef.current) {
          strokeRef.current = null;
        } else {
          strokeRef.current = [point];
          strokeLength = 0;
        }
        paintOverlay();
        return;
      }
      if (propsRef.current.editorControls && ["draw","erase"].includes(propsRef.current.mode)) return;
      const p = imagePoint(e);
      if (!p) return;
      const mode = propsRef.current.mode;
      if (mode === "point" && !propsRef.current.quickBoxes) {
        propsRef.current.onPoint?.([p.x, p.y]);
      } else if (mode === "box" || propsRef.current.quickBoxes) {
        if (boxStart.current) {
          const a = boxStart.current;
          boxStart.current = null;
          propsRef.current.onBoxComplete?.([
            Math.min(a.x, p.x),
            Math.min(a.y, p.y),
            Math.max(a.x, p.x),
            Math.max(a.y, p.y),
          ]);
          strokeRef.current = null;
        } else {
          propsRef.current.onBoxDrawStart?.();
          boxStart.current = p;
          const mark = 3;
          strokeRef.current = [
            { x: p.x - mark, y: p.y - mark },
            { x: p.x + mark, y: p.y - mark },
            { x: p.x + mark, y: p.y + mark },
            { x: p.x - mark, y: p.y + mark },
            { x: p.x - mark, y: p.y - mark },
          ];
        }
        paintOverlay();
      } else if (
        mode === "draw" ||
        mode === "erase" ||
        mode === "soma" ||
        mode === "coverage"
      ) {
        strokeRef.current = [p];
        strokeLength = 0;
        paintOverlay();
      } else if (mode === "branch") {
        branchRef.current = [p];
        paintOverlay();
      }
    };
    const onMove = (e: MouseEvent) => {
      const p = imagePoint(e);
      if (!p) return;
      if (boxStart.current) {
        const a = boxStart.current;
        strokeRef.current = [a, { x: p.x, y: a.y }, p, { x: a.x, y: p.y }, a];
        paintOverlay();
        return;
      }
      if (strokeRef.current) {
        strokeLength += dist(
          strokeRef.current[strokeRef.current.length - 1],
          p,
        );
        strokeRef.current.push(p);
        const start = strokeRef.current[0];
        const zoom = viewer.viewport.getZoom(true);
        const thresh = Math.max(
          0.1,
          12 / viewer.viewport.viewportToImageZoom(zoom),
        );
        if (
          !propsRef.current.cellposeControls &&
          !drawingDrag && strokeRef.current.length >= 8 &&
          dist(p, start) <= thresh &&
          strokeLength > 3 * thresh
        ) {
          const pts = strokeRef.current.slice();
          strokeRef.current = null;
          propsRef.current.onLoopComplete(pts);
        }
        paintOverlay();
      } else if (branchRef.current) {
        branchRef.current.push(p);
        paintOverlay();
      }
    };
    const onUp = (e: MouseEvent) => {
      if (drawingDrag) {
        drawingDrag = false;
        const points = strokeRef.current;
        strokeRef.current = null;
        const minPoints = propsRef.current.brushPaint ? 1 : 3;
        if (points && points.length >= minPoints) propsRef.current.onLoopComplete(points);
        paintOverlay();
      }
      if (branchRef.current && branchRef.current.length >= 2) {
        const pts = branchRef.current.slice();
        branchRef.current = null;
        propsRef.current.onBranchComplete(
          pts,
          propsRef.current.branchRadius || 2,
        );
        paintOverlay();
      }
    };
    const onClick = (e: MouseEvent) => {
      if (skipClick) {
        skipClick = false;
        return;
      }
      const current = propsRef.current;
      if (current.cellposeControls) {
        if (Math.hypot(e.clientX - down.x, e.clientY - down.y) >= 3) return;
        if (strokeRef.current) return;
        const point = imagePoint(e);
        if (!point) return;
        const hit = hitTest(point);
        if (e.ctrlKey) {
          if (!current.readOnly) current.onDeleteAt?.(point, !!hit, hit);
          return;
        }
        if (e.altKey) {
          if (!current.readOnly) current.onMergeAt?.(point, hit);
          return;
        }
        current.onSelect(hit ? [hit] : [], false);
        return;
      }
      if (current.editorControls) {
        if (Math.hypot(e.clientX-down.x,e.clientY-down.y) >= 3 || e.shiftKey) return;
        const p = imagePoint(e);
        if (!p) return;
        if (e.ctrlKey) {
          if (!current.readOnly) current.onDeleteAt?.(p, current.showMasks && !!hitTest(p));
          return;
        }
        if (current.measuring) { current.onMeasure?.(p); return; }
      }
      if (current.readOnly && !current.editorControls) return;
      if (propsRef.current.mode === "point" && !current.readOnly) {
        const point = imagePoint(e);
        if (point) propsRef.current.onPoint?.([point.x, point.y]);
        return;
      }
      if (
        propsRef.current.mode !== "select" &&
        propsRef.current.mode !== "box" &&
        !propsRef.current.quickBoxes
      )
        return;
      if (strokeRef.current) return;
      const p = imagePoint(e);
      if (!p) return;
      const boxes = propsRef.current.boxes || [];
      const boxHits = boxes.filter(
        (b) =>
          p.x >= b.xyxy[0] &&
          p.x <= b.xyxy[2] &&
          p.y >= b.xyxy[1] &&
          p.y <= b.xyxy[3],
      );
      if (boxHits.length) {
        const current = boxHits.findIndex(
          (b) => b.id === propsRef.current.selectedBoxId,
        );
        propsRef.current.onBoxSelect?.(
          boxHits[(current + 1) % boxHits.length].id,
        );
        return;
      }
      propsRef.current.onBoxSelect?.("");
      const hit = hitTest(p);
      propsRef.current.onSelect(hit ? [hit] : [], e.shiftKey);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        gesture = null;
        strokeRef.current = null;
        boxStart.current = null;
        branchRef.current = null;
        paintOverlay();
      }
    };

    canvas.addEventListener("contextmenu", onContext);
    canvas.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    canvas.addEventListener("click", onClick);
    window.addEventListener("keydown", onKey);

    function imagePoint(e: MouseEvent) {
      const viewer = viewerRef.current;
      if (!viewer) return null;
      const rect = canvas.getBoundingClientRect();
      const webPoint = new OpenSeadragon.Point(
        e.clientX - rect.left,
        e.clientY - rect.top,
      );
      const viewportPoint = viewer.viewport.pointFromPixel(webPoint);
      const imagePoint =
        viewer.viewport.viewportToImageCoordinates(viewportPoint);
      return { x: imagePoint.x, y: imagePoint.y };
    }

    function hitTest(p: { x: number; y: number }) {
      const cells = propsRef.current.cells;
      // Cycle overlapping: prefer smallest area containing point among selected order
      const hits: string[] = [];
      for (const c of cells) {
        const m = c.mask;
        if (!m) continue;
        if (
          p.x >= m.x &&
          p.x < m.x + m.width &&
          p.y >= m.y &&
          p.y < m.y + m.height
        ) {
          const mask = maskCache.current.get(c.id);
          const ix = Math.floor(p.x - m.x),
            iy = Math.floor(p.y - m.y);
          if (mask && mask.pixels[(iy * mask.width + ix) * 4] > 0)
            hits.push(c.id);
        }
      }
      if (!hits.length) return null;
      const sel = propsRef.current.selectedIds;
      if (sel.length === 1 && hits.includes(sel[0])) {
        const idx = hits.indexOf(sel[0]);
        return hits[(idx + 1) % hits.length];
      }
      return hits[0];
    }

    function paintOverlay() {
      if (!frame)
        frame = requestAnimationFrame(() => {
          frame = 0;
          renderOverlay();
        });
    }

    function renderOverlay() {
      const viewer = viewerRef.current;
      const canvas = overlayRef.current;
      if (!viewer || !canvas) return;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      const rect = hostRef.current!.getBoundingClientRect();
      if (canvas.width !== Math.round(rect.width))
        canvas.width = Math.round(rect.width);
      if (canvas.height !== Math.round(rect.height))
        canvas.height = Math.round(rect.height);
      ctx.clearRect(0, 0, canvas.width, canvas.height);

      const p = propsRef.current;
      const displayBoxes = (p.boxes || []).map((box) =>
        gesture?.id === box.id
          ? { ...box, xyxy: gesture.preview, target_xy: gesture.nextTarget }
          : box,
      );
      if (gesture?.kind === "draw")
        displayBoxes.push({
          id: "draft",
          xyxy: gesture.preview,
          target_xy: undefined,
        });
      for (const box of displayBoxes) {
        const a = imgToPixel({ x: box.xyxy[0], y: box.xyxy[1] }),
          b = imgToPixel({ x: box.xyxy[2], y: box.xyxy[3] });
        const selected = box.id === p.selectedBoxId;
        // Screen-space widths keep boxes visible at every zoom level.
        ctx.strokeStyle = "#061a38";
        ctx.lineWidth = selected ? 6 : 4;
        ctx.strokeRect(a.x, a.y, b.x - a.x, b.y - a.y);
        ctx.strokeStyle = selected ? "#00c8ff" : box.color || "#0066ff";
        ctx.lineWidth = selected ? 4 : 3;
        ctx.strokeRect(a.x, a.y, b.x - a.x, b.y - a.y);
        if (box.id === p.selectedBoxId && p.onBoxChange) {
          ctx.fillStyle = "#00c8ff";
          for (const [x, y] of [
            [a.x, a.y],
            [b.x, a.y],
            [b.x, b.y],
            [a.x, b.y],
          ])
            ctx.fillRect(x - 4, y - 4, 8, 8);
        }
        if (box.target_xy && !p.hideTargets) {
          const t = imgToPixel({ x: box.target_xy[0], y: box.target_xy[1] });
          ctx.beginPath();
          ctx.moveTo(t.x - 7, t.y);
          ctx.lineTo(t.x + 7, t.y);
          ctx.moveTo(t.x, t.y - 7);
          ctx.lineTo(t.x, t.y + 7);
          ctx.stroke();
        }
      }
      if (p.region) {
        const a = imgToPixel({ x: p.region.x, y: p.region.y });
        const b = imgToPixel({
          x: p.region.x + p.region.width,
          y: p.region.y + p.region.height,
        });
        ctx.strokeStyle = "#5eb1ff";
        ctx.lineWidth = 2;
        ctx.setLineDash([6, 4]);
        ctx.strokeRect(a.x, a.y, b.x - a.x, b.y - a.y);
        ctx.setLineDash([]);
      }

      for (const area of p.coverage || []) {
        const a = imgToPixel({ x: area.x, y: area.y }),
          b = imgToPixel({ x: area.x + area.width, y: area.y + area.height });
        ctx.strokeStyle =
          area.kind === "uncertain"
            ? "#ffab40"
            : area.kind === "background"
              ? "#b39ddb"
              : "#6bcf8e";
        ctx.lineWidth = 1.5;
        ctx.setLineDash([6, 4]);
        ctx.strokeRect(a.x, a.y, b.x - a.x, b.y - a.y);
        ctx.setLineDash([]);
        ctx.fillStyle = ctx.strokeStyle;
        ctx.font = "12px sans-serif";
        ctx.fillText(area.kind.replace(/_/g, " "), a.x + 3, a.y + 14);
      }
      // Skip heavy mask blits while the viewport is moving; redraw on settle.
      if (!viewportBusy && (p.showMasks || p.showOutlines)) {
        for (const c of p.cells) {
          const m = c.mask;
          if (!m) continue;
          const tl = imgToPixel({ x: m.x, y: m.y });
          const br = imgToPixel({ x: m.x + m.width, y: m.y + m.height });
          ctx.globalAlpha = p.showMasks ? p.fillOpacity : 0;
          ctx.fillStyle = c.color || "#4FC3F7";
          const mask = maskCache.current.get(c.id);
          if (p.showMasks && mask)
            ctx.drawImage(mask.fill, tl.x, tl.y, br.x - tl.x, br.y - tl.y);
          ctx.globalAlpha = 1;
          if (p.showOutlines || p.selectedIds.includes(c.id)) {
            ctx.strokeStyle = p.selectedIds.includes(c.id)
              ? "#fff"
              : c.color || "#4FC3F7";
            ctx.lineWidth = p.selectedIds.includes(c.id) ? 2.5 : 1;
            if (mask)
              ctx.drawImage(mask.outline, tl.x, tl.y, br.x - tl.x, br.y - tl.y);
          }
        }
      }

      const stroke = strokeRef.current;
      if (stroke && stroke.length) {
        ctx.beginPath();
        stroke.forEach((pt, i) => {
          const q = imgToPixel(pt);
          if (i === 0) ctx.moveTo(q.x, q.y);
          else ctx.lineTo(q.x, q.y);
        });
        ctx.strokeStyle =
          propsRef.current.mode === "erase" ? "#ef6b6b" : "#5eb1ff";
        const radius = propsRef.current.cellposeControls
          ? 1
          : propsRef.current.brushPaint
            ? propsRef.current.brushRadius || 6
            : 1;
        const a = imgToPixel({ x: 0, y: 0 });
        const b = imgToPixel({ x: propsRef.current.cellposeControls ? 2 : radius, y: 0 });
        ctx.lineCap = "round";
        ctx.lineJoin = "round";
        ctx.strokeStyle = propsRef.current.cellposeControls
          ? "#ff3b3b"
          : propsRef.current.mode === "erase" ? "#ef6b6b" : "#5eb1ff";
        ctx.lineWidth = propsRef.current.cellposeControls
          ? Math.max(1, Math.hypot(b.x - a.x, b.y - a.y))
          : propsRef.current.brushPaint
            ? Math.max(2, Math.hypot(b.x - a.x, b.y - a.y) * 2)
            : 2;
        ctx.stroke();
        if (propsRef.current.cellposeControls && stroke[0]) {
          const startPx = imgToPixel(stroke[0]);
          ctx.beginPath();
          ctx.arc(startPx.x, startPx.y, 5, 0, Math.PI * 2);
          ctx.strokeStyle = "#ff3b3b";
          ctx.lineWidth = 2;
          ctx.stroke();
        }
      }
      const branch = branchRef.current;
      if (branch && branch.length) {
        ctx.beginPath();
        branch.forEach((pt, i) => {
          const q = imgToPixel(pt);
          if (i === 0) ctx.moveTo(q.x, q.y);
          else ctx.lineTo(q.x, q.y);
        });
        ctx.strokeStyle = "#81C784";
        ctx.lineWidth = 3;
        ctx.stroke();
      }
      const ruler = p.rulerPoints || [];
      const points = ruler.map(imgToPixel);
      if (points.length === 2) {
        const dx = Math.abs(ruler[0].x - ruler[1].x);
        const dy = Math.abs(ruler[0].y - ruler[1].y);
        const length = Math.hypot(dx, dy);
        const mid = {
          x: (points[0].x + points[1].x) / 2,
          y: (points[0].y + points[1].y) / 2,
        };
        ctx.lineCap = "round";
        ctx.strokeStyle = "#000";
        ctx.lineWidth = 4;
        ctx.beginPath();
        ctx.moveTo(points[0].x, points[0].y);
        ctx.lineTo(points[1].x, points[1].y);
        ctx.stroke();
        ctx.strokeStyle = "#fff";
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(points[0].x, points[0].y);
        ctx.lineTo(points[1].x, points[1].y);
        ctx.stroke();
        const label = `${length.toFixed(1)} px`;
        ctx.font = "600 13px Segoe UI, system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "bottom";
        ctx.lineWidth = 3;
        ctx.strokeStyle = "#000";
        ctx.strokeText(label, mid.x, mid.y - 8);
        ctx.fillStyle = "#fff";
        ctx.fillText(label, mid.x, mid.y - 8);
      }
      for (const pt of points) {
        ctx.beginPath();
        ctx.arc(pt.x, pt.y, 4, 0, Math.PI * 2);
        ctx.fillStyle = "#fff";
        ctx.fill();
        ctx.lineWidth = 2;
        ctx.strokeStyle = "#000";
        ctx.stroke();
      }

      function imgToPixel(pt: { x: number; y: number }) {
        const vp = viewer!.viewport.imageToViewportCoordinates(pt.x, pt.y);
        const pix = viewer!.viewport.pixelFromPoint(vp);
        return { x: pix.x, y: pix.y };
      }
    }

    return () => {
      cancelAnimationFrame(frame);
      if (panRaf) cancelAnimationFrame(panRaf);
      repaint.current = () => {};
      strokeRef.current = null;
      branchRef.current = null;
      boxStart.current = null;
      canvas.removeEventListener("mousedown", panStart);
      window.removeEventListener("mousemove", gestureMove);
      canvas.removeEventListener("mousemove", panMove);
      window.removeEventListener("mouseup", panEnd);
      canvas.removeEventListener("wheel", wheel);
      canvas.removeEventListener("contextmenu", onContext);
      canvas.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
      canvas.removeEventListener("click", onClick);
      window.removeEventListener("keydown", onKey);
      // A canceled, unopened viewer has no valid image coordinate system.
      // React StrictMode mounts/cleans up once before the actual image opens.
      if (viewer.isOpen()) {
        const center = viewer.viewport.viewportToImageCoordinates(
          viewer.viewport.getCenter(),
        );
        savedViewport.current = {
          x: center.x,
          y: center.y,
          zoom: viewer.viewport.viewportToImageZoom(viewer.viewport.getZoom()),
        };
      }
      viewer.destroy();
      viewerRef.current = null;
    };
  }, [props.planeId, props.width, props.height, props.imageUrl]);

  useEffect(() => {
    let canceled = false;
    overlayRef.current?.removeAttribute("data-mask-ready");
    const abort = new AbortController();
    const cells = props.cells.filter((cell: any) => cell.mask);
    const keys = new Set(cells.map((cell: any) => cell.id));
    for (const id of maskCache.current.keys())
      if (!keys.has(id)) maskCache.current.delete(id);
    const load = async (cell: any) => {
      const url =
        cell.mask.suggestion_url ||
        `/api/masks/file?path=${encodeURIComponent(cell.mask.mask_path)}`;
      const key = `${props.planeId}:${url}:${cell.mask.revision}:${cell.color}`;
      if (maskCache.current.get(cell.id)?.key === key) return;
      maskCache.current.delete(cell.id);
      const response = await fetch(url, {
        signal: abort.signal,
        headers: { Authorization: `Bearer ${getToken()}` },
      });
      if (!response.ok) throw new Error("Mask load failed");
      const decoded = parseNpyMask(await response.arrayBuffer());
      const fill = document.createElement("canvas");
      fill.width = decoded.width;
      fill.height = decoded.height;
      const context = fill.getContext("2d")!;
      const pixels = npyMaskToRgba(decoded);
      const outline = document.createElement("canvas");
      outline.width = decoded.width;
      outline.height = decoded.height;
      const color = cell.color || "#4FC3F7";
      const rgb = [1, 3, 5].map((offset) =>
        parseInt(color.slice(offset, offset + 2), 16),
      );
      const colored = context.createImageData(decoded.width, decoded.height),
        edge = context.createImageData(decoded.width, decoded.height);
      let area = 0;
      for (let y = 0; y < decoded.height; y++)
        for (let x = 0; x < decoded.width; x++) {
          const i = y * decoded.width + x;
          if (!pixels[4 * i]) continue;
          area++;
          const offset = 4 * i;
          colored.data[offset] = rgb[0];
          colored.data[offset + 1] = rgb[1];
          colored.data[offset + 2] = rgb[2];
          colored.data[offset + 3] = 255;
          if (
            x === 0 ||
            y === 0 ||
            x === decoded.width - 1 ||
            y === decoded.height - 1 ||
            !pixels[4 * (i - 1)] ||
            !pixels[4 * (i + 1)] ||
            !pixels[4 * (i - decoded.width)] ||
            !pixels[4 * (i + decoded.width)]
          ) {
            edge.data[offset] = rgb[0];
            edge.data[offset + 1] = rgb[1];
            edge.data[offset + 2] = rgb[2];
            edge.data[offset + 3] = 255;
          }
        }
      context.putImageData(colored, 0, 0);
      outline.getContext("2d")!.putImageData(edge, 0, 0);
      if (!canceled) {
        if (propsRef.current.selectedIds.includes(cell.id))
          propsRef.current.onMaskArea?.(area);
        maskCache.current.set(cell.id, {
          key,
          fill,
          outline,
          pixels,
          width: fill.width,
        });
        repaint.current();
      }
    };
    // Bound concurrent fetch/decode work when a dense field has many cells.
    const queue = cells.values();
    const worker = async () => {
      for (const cell of queue) {
        if (canceled) return;
        await load(cell);
      }
    };
    Promise.all(Array.from({ length: Math.min(4, cells.length) }, worker))
      .then(() => {
        if (!canceled) {
          overlayRef.current?.setAttribute("data-mask-ready", "true");
          repaint.current();
        }
      })
      .catch((e) => {
        if (!canceled) console.error(e);
      });
    return () => {
      canceled = true;
      abort.abort();
    };
  }, [props.cells, props.planeId]);

  useEffect(() => {
    repaint.current();
    // Overlay edits do not resize the window or reload underlying WSI tiles.
  }, [
    props.cells,
    props.rulerPoints,
    props.coverage,
    props.boxes,
    props.selectedBoxId,
    props.selectedIds,
    props.showMasks,
    props.showOutlines,
    props.fillOpacity,
    props.region,
  ]);

  useEffect(() => {
    const viewer = viewerRef.current;
    if (viewer?.isOpen() && workRegionKey !== activeRegion.current) {
      applyWorkClip(viewer, propsRef.current.region);
      fitRegion(viewer, propsRef.current.region);
      clampPanToWorkRegion(viewer, propsRef.current.region);
      activeRegion.current = workRegionKey;
    }
  }, [workRegionKey]);

  useEffect(() => {
    const viewer = viewerRef.current,
      view = props.syncView;
    if (viewer?.isOpen() && view) fitRegion(viewer, view);
  }, [props.syncView, props.planeId]);
  return (
    <div style={{ position: "relative", width: "100%", height: "100%" }}>
      <div className="osd-host" ref={hostRef} />
      <canvas
        aria-label={
          props.readOnly
            ? "Neighbor annotation overlay"
            : "Editable annotation overlay"
        }
        className="overlay-canvas interactive"
        ref={overlayRef}
      />
    </div>
  );
}
