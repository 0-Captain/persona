// Progressive WebSpatial 2.0 surface wrapper for signed-in Persona panels (Sidebar, SidebarRail, SidePanel, Tasks).
// In 2D browsers renders plain semantic HTML synchronously with zero SDK imports; in spatial runtimes
// lazily mounts SpatialSurfaceInner (which uses the WebSpatial JSX runtime) so enable-xr
// genuinely spatializes the element via withSpatialized2DElementContainer.
import { lazy, Suspense, type HTMLAttributes, type Ref } from "react";
import { useSpatialActive } from "../lib/spatial";

const LazySpatialSurfaceInner = lazy(() =>
  import("./SpatialSurfaceInner").then((m) => ({ default: m.SpatialSurfaceInner })),
);

export interface SpatialSurfaceProps extends Omit<HTMLAttributes<HTMLElement>, "enable-xr" | "enable-xr-monitor"> {
  as: "aside" | "div";
  surfaceRef?: Ref<HTMLElement> | Ref<HTMLDivElement>;
  [key: `data-${string}`]: string | boolean | undefined;
}

export function SpatialSurface({ as, surfaceRef, children, ...props }: SpatialSurfaceProps) {
  const spatial = useSpatialActive();
  const plain =
    as === "aside" ? (
      <aside ref={surfaceRef as Ref<HTMLElement>} {...props}>
        {children}
      </aside>
    ) : (
      <div ref={surfaceRef as Ref<HTMLDivElement>} {...props}>
        {children}
      </div>
    );
  if (!spatial) return plain;
  return (
    <Suspense fallback={plain}>
      <LazySpatialSurfaceInner as={as} innerRef={surfaceRef} {...props}>
        {children}
      </LazySpatialSurfaceInner>
    </Suspense>
  );
}
