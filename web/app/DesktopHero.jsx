'use client';

import { useRef } from 'react';
import LaserFlow from './LaserFlow';
import RexInstallerDemo from './RexInstallerDemo';

export default function DesktopHero() {
  const surfaceRef = useRef(null);

  return (
    <div className="hero-desktop" aria-label="Example gbox terminal session">
      <LaserFlow
        className="desktop-laser"
        surfaceRef={surfaceRef}
        beamPosition={0.63}
        color="#3847ff"
        intensity={1.8}
        flare={1.5}
        spread={1.15}
        spill={1}
        fog={0.15}
        dust={2}
        revealRadius={350}
        revealOpacity={0.6}
        speed={2.65}
        seed={2}
        mouseInteraction={false}
        dpr={1}
        aria-hidden="true"
      />
      <div className="desktop-terminal" ref={surfaceRef}>
        <RexInstallerDemo />
      </div>
    </div>
  );
}
