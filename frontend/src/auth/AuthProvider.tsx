import { useEffect, useState } from "react";
import type { ReactNode } from "react";
import { createAuthStore } from "./auth-store";
import { AuthContext } from "./auth-context";

export function AuthProvider({ children }: { children: ReactNode }) {
  // Создание не запускает запросы: они начинаются после подключения Provider.
  const [store] = useState(createAuthStore);

  // Cleanup отменяет запросы, закрывает канал и подписку; StrictMode допустим.
  useEffect(() => store.start(), [store]);

  return <AuthContext.Provider value={store}>{children}</AuthContext.Provider>;
}
