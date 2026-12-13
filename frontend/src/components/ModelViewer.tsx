import { Canvas, ThreeEvent, useLoader } from "@react-three/fiber";
import { Bounds, Grid, OrbitControls } from "@react-three/drei";
import { ReactNode, Suspense, useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";

export type Paint = {
  regions: Uint16Array; // região de cada triângulo (mesma ordem do STL)
  regionSlots: number[]; // cor (slot) de cada região
  palette: string[]; // hex por slot
};

type Props = {
  url: string;
  paint?: Paint | null;
  onPickRegion?: (region: number, button: number) => void;
  parts?: { url: string; hex: string }[] | null;
  explode?: number; // 0..1
  overlay?: ReactNode; // desenhado em coordenadas do STL (mm, Z para cima)
};

const BASE = "#d9822b";

function PaintedModel({ url, paint, onPickRegion }: { url: string; paint?: Paint | null; onPickRegion?: Props["onPickRegion"] }) {
  const geom = useLoader(STLLoader, url);
  const [hover, setHover] = useState(-1);
  const g = useMemo(() => {
    const c = geom.clone();
    c.computeVertexNormals();
    return c;
  }, [geom]);
  const nTri = g.attributes.position.count / 3;
  const valid = !!paint && paint.regions.length === nTri;

  useEffect(() => {
    if (!valid || !paint) {
      g.deleteAttribute("color");
      return;
    }
    const cols = paint.palette.map((h) => new THREE.Color(h));
    const arr = new Float32Array(nTri * 9);
    const tmp = new THREE.Color();
    for (let f = 0; f < nTri; f++) {
      const r = paint.regions[f];
      const c = cols[paint.regionSlots[r] ?? 0] ?? cols[0];
      tmp.copy(c);
      if (r === hover) tmp.lerp(new THREE.Color("#ffffff"), 0.35);
      for (let k = 0; k < 3; k++) {
        arr[f * 9 + k * 3] = tmp.r;
        arr[f * 9 + k * 3 + 1] = tmp.g;
        arr[f * 9 + k * 3 + 2] = tmp.b;
      }
    }
    g.setAttribute("color", new THREE.BufferAttribute(arr, 3));
  }, [g, paint, hover, valid, nTri]);

  const regionAt = (e: ThreeEvent<PointerEvent | MouseEvent>) =>
    valid && paint && e.faceIndex != null ? paint.regions[e.faceIndex] : -1;

  return (
    <mesh
      geometry={g}
      rotation={[-Math.PI / 2, 0, 0]}
      castShadow
      onPointerMove={onPickRegion && valid ? (e) => { e.stopPropagation(); const r = regionAt(e); if (r !== hover) setHover(r); } : undefined}
      onPointerOut={() => setHover(-1)}
      onClick={onPickRegion && valid ? (e) => { e.stopPropagation(); if (e.delta > 4) return; const r = regionAt(e); if (r >= 0) onPickRegion(r, 0); } : undefined}
      onContextMenu={onPickRegion && valid ? (e) => { e.stopPropagation(); (e.nativeEvent as MouseEvent).preventDefault?.(); const r = regionAt(e); if (r >= 0) onPickRegion(r, 2); } : undefined}
    >
      <meshStandardMaterial key={valid ? "vc" : "solid"} vertexColors={valid} color={valid ? "#ffffff" : BASE} roughness={0.55} metalness={0.05} />
    </mesh>
  );
}

function Parts({ parts, explode }: { parts: { url: string; hex: string }[]; explode: number }) {
  const geoms = useLoader(STLLoader, parts.map((p) => p.url));
  const data = useMemo(() => {
    const gs = geoms.map((g) => { const c = g.clone(); c.computeVertexNormals(); c.computeBoundingBox(); return c; });
    const all = new THREE.Box3();
    gs.forEach((g) => all.union(g.boundingBox!));
    const center = all.getCenter(new THREE.Vector3());
    const size = all.getSize(new THREE.Vector3()).length();
    return gs.map((g) => {
      const c = g.boundingBox!.getCenter(new THREE.Vector3());
      const dir = c.clone().sub(center);
      if (dir.length() < 1e-6) dir.set(0, 0, 0);
      else dir.normalize();
      return { g, dir, size };
    });
  }, [geoms]);
  return (
    <group rotation={[-Math.PI / 2, 0, 0]}>
      {data.map(({ g, dir, size }, i) => (
        <mesh key={i} geometry={g} position={dir.clone().multiplyScalar(explode * size * 0.35).toArray()} castShadow>
          <meshStandardMaterial color={parts[i].hex} roughness={0.55} metalness={0.05} />
        </mesh>
      ))}
    </group>
  );
}

export default function ModelViewer({ url, paint, onPickRegion, parts, explode = 0, overlay }: Props) {
  const wrap = useRef<HTMLDivElement>(null);
  return (
    <div className={`viewer ${onPickRegion ? "painting" : ""}`} ref={wrap} onContextMenu={(e) => onPickRegion && e.preventDefault()}>
      <Canvas camera={{ position: [150, 120, 150], fov: 40, near: 0.1, far: 5000 }} shadows>
        <color attach="background" args={["#1d2024"]} />
        <ambientLight intensity={0.55} />
        <directionalLight position={[200, 300, 150]} intensity={1.3} castShadow />
        <directionalLight position={[-200, 100, -150]} intensity={0.45} />
        <Suspense fallback={null}>
          <Bounds fit clip observe margin={1.3} key={parts ? "parts" : url}>
            {parts && parts.length ? <Parts parts={parts} explode={explode} /> : <PaintedModel url={url} paint={paint} onPickRegion={onPickRegion} />}
          </Bounds>
        </Suspense>
        {overlay && <group rotation={[-Math.PI / 2, 0, 0]}>{overlay}</group>}
        <Grid args={[300, 300]} cellSize={10} sectionSize={50} cellColor="#3a3f45" sectionColor="#59616b" fadeDistance={600} infiniteGrid />
        <OrbitControls makeDefault />
        <axesHelper args={[20]} />
      </Canvas>
    </div>
  );
}
