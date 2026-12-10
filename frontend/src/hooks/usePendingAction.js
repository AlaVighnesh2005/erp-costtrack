import { useCallback, useRef, useState } from "react";

// Take the lock synchronously so repeated events cannot start a second request
// before React has rendered the disabled control.
export function usePendingAction() {
  const running = useRef(false);
  const [pending, setPending] = useState(null);
  const run = useCallback(async (action, operation) => {
    if (running.current) return;
    running.current = true;
    setPending(action);
    try {
      return await operation();
    } finally {
      running.current = false;
      setPending(null);
    }
  }, []);
  return { pending, run };
}
