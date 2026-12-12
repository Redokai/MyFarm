import { Canvas, useLoader } from "@react-three/fiber";
import { Bounds, Grid, OrbitControls } from "@react-three/drei";
import { Suspense, useMemo } from "react";

import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";

function Model({ url }: { url: string }) {
  const geom = useLoader(STLLoader, url);
  const g = useMemo(() => {
    const c = geom.clone();
    c.computeVertexNormals();
    return c;
  }, [geom]);
  // STL é Z-up (mm); three.js é Y-up
  return (
    <mesh geometry={g} rotation={[-Math.PI / 2, 0, 0]} castShadow>
      <meshStandardMaterial color="#d9822b" roughness={0.55} metalness={0.05} />
    </mesh>
  );
}

export default function ModelViewer({ url }: { url: string }) {
  return (
    <div className="viewer">
      <Canvas camera={{ position: [150, 120, 150], fov: 40, near: 0.1, far: 5000 }} shadows>
        <color attach="background" args={["#1d2024"]} />
        <ambientLight intensity={0.5} />
        <directionalLight position={[200, 300, 150]} intensity={1.4} castShadow />
        <directionalLight position={[-200, 100, -150]} intensity={0.4} />
        <Suspense fallback={null}>
          <Bounds fit clip observe margin={1.3} key={url}>
            <Model url={url} />
          </Bounds>
        </Suspense>
        <Grid args={[300, 300]} cellSize={10} sectionSize={50} cellColor="#3a3f45" sectionColor="#59616b" fadeDistance={600} infiniteGrid />
        <OrbitControls makeDefault />
        <axesHelper args={[20]} />
      </Canvas>
    </div>
  );
}

