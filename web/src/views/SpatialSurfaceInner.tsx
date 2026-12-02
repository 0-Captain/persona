/** @jsxImportSource @webspatial/react-sdk */
// Lazy-loaded WebSpatial 2.0 spatialized 2D panel wrapper for signed-in Persona surfaces.
// Compiled exclusively with `@webspatial/react-sdk/jsx-runtime` so `enable-xr` invokes
// `withSpatialized2DElementContainer` and applies `--xr-back` / `--xr-background-material`
// without adding `@webspatial/react-sdk` to the 2D first-screen bundle.
import type { HTMLAttributes, Ref } from "react";

export interface SpatialSurfaceInnerProps extends Omit<HTMLAttributes<HTMLElement>, "enable-xr" | "enable-xr-monitor"> {
  as: "aside" | "div";
  innerRef?: Ref<HTMLElement> | Ref<HTMLDivElement>;
  [key: `data-${string}`]: string | boolean | undefined;
}

export function SpatialSurfaceInner({ as, innerRef, children, ...props }: SpatialSurfaceInnerProps) {
  if (as === "aside") {
    return (
      <aside ref={innerRef as Ref<HTMLElement>} {...props} enable-xr>
        {children}
      </aside>
    );
  }
  return (
    <div ref={innerRef as Ref<HTMLDivElement>} {...props} enable-xr>
      {children}
    </div>
  );
}
