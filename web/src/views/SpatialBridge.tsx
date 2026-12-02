// Lazy-loaded WebSpatial 2.0 runtime bridge for PICO Space Pro (PICO OS 6).
// Ordinary 2D browsers pass children through with zero overhead and never load `@webspatial/react-sdk`.
import { useEffect, useState, type ComponentType, type ReactNode } from "react";
import { isWebSpatialRuntime, setSpatialDocumentState } from "../lib/spatial";

type SpatialBootComponent = ComponentType<{
  children: ReactNode;
  onReady?: () => void;
  onError?: (error: unknown) => void;
}>;

interface LoadedWebSpatialSdk {
  SpatialBoot: SpatialBootComponent;
  useSpatialReady: () => boolean;
  bootSpatial?: () => Promise<void>;
}

let cachedSdk: LoadedWebSpatialSdk | null = null;

/** Preloads `@webspatial/react-sdk` before initial render when running inside a spatial runtime. */
export async function preloadWebSpatialSdk(): Promise<LoadedWebSpatialSdk | null> {
  if (!isWebSpatialRuntime()) return null;
  if (cachedSdk) return cachedSdk;
  try {
    const mod = await import("@webspatial/react-sdk");
    const sdk: LoadedWebSpatialSdk = {
      SpatialBoot: mod.SpatialBoot,
      useSpatialReady: mod.useSpatialReady,
      bootSpatial: mod.bootSpatial,
    };
    cachedSdk = sdk;
    try {
      await sdk.bootSpatial?.();
    } catch {
      // Allow <SpatialBoot> to drive readiness or fall back cleanly on boot errors.
    }
    return sdk;
  } catch {
    return null;
  }
}

/** Test helper to clear the cached dynamic SDK module between isolated runs. */
export function resetSpatialBridgeForTest(): void {
  cachedSdk = null;
}

function SpatialReadySync({ useSpatialReady, children }: { useSpatialReady: () => boolean; children: ReactNode }) {
  const ready = useSpatialReady();
  useEffect(() => {
    setSpatialDocumentState(true, ready);
  }, [ready]);
  return <>{children}</>;
}

/**
 * Wraps the app in WebSpatial's `<SpatialBoot>` when a WebSpatial runtime is detected, syncing spatial
 * readiness onto `document.documentElement` (`data-spatial="true"` + `html.is-spatial`).
 * In ordinary 2D browsers, renders `children` directly with zero overhead.
 */
export function SpatialBridge({ children }: { children: ReactNode }) {
  const spatial = isWebSpatialRuntime();
  const [sdk, setSdk] = useState<LoadedWebSpatialSdk | null>(() => (spatial ? cachedSdk : null));
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!spatial) return;
    const root = document.documentElement;
    const hadClass = root.classList.contains("is-spatial");
    const prevSpatial = root.dataset.spatial;
    setSpatialDocumentState(true, false);

    let live = true;
    if (!cachedSdk) {
      void preloadWebSpatialSdk().then((loaded) => {
        if (!live) return;
        if (loaded) setSdk(loaded);
        else setFailed(true);
      });
    }

    return () => {
      live = false;
      if (hadClass || prevSpatial === "true") {
        if (prevSpatial !== undefined) root.dataset.spatial = prevSpatial;
        else delete root.dataset.spatial;
        delete root.dataset.spatialReady;
        root.classList.toggle("is-spatial", hadClass);
      } else {
        setSpatialDocumentState(false);
      }
    };
  }, [spatial]);

  if (!spatial || failed) return <>{children}</>;
  if (!sdk) return null;

  const { SpatialBoot, useSpatialReady } = sdk;
  return (
    <SpatialBoot onError={() => setFailed(true)}>
      <SpatialReadySync useSpatialReady={useSpatialReady}>{children}</SpatialReadySync>
    </SpatialBoot>
  );
}

export { SpatialBridge as SpatialShell };
