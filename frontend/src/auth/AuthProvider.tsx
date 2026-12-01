import { useEffect, useState } from "react";
import type { ReactNode } from "react";
import { createAuthStore } from "./auth-store";
import { AuthContext } from "./auth-context";

export function AuthProvider({ children }: { children: ReactNode }) {
  // Создание не запускает запросы: они начинаются после подключения Provider.
  const [store] = useState(createAuthStore);

  // Cleanup отменяет запросы, таймер и подписку.
  // Повторный запуск в StrictMode допустим.
  useEffect(() => store.start(), [store]);

  return <AuthContext.Provider value={store}>{children}</AuthContext.Provider>;
}
