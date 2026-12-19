import { createContext, useContext, useSyncExternalStore } from "react";
import type { AuthStore } from "./auth-store";

export const AuthContext = createContext<AuthStore | null>(null);

// Подписываем React на изменения сессии без копирования её в компоненты.
export function useAuth() {
  const store = useContext(AuthContext);

  if (!store) {
    throw new Error("useAuth должен использоваться внутри AuthProvider.");
  }

  const snapshot = useSyncExternalStore(store.subscribe, store.getSnapshot);

  return {
    ...snapshot,
    getIdentitySignal: store.getIdentitySignal,
    login: store.login,
    register: store.register,
    logout: store.logout,
    logoutAll: store.logoutAll,
    deleteAccount: store.deleteAccount,
    updateProfile: store.updateProfile,
    changePassword: store.changePassword,
    regenerateRecoveryCode: store.regenerateRecoveryCode,
    revokeSession: store.revokeSession,
    setPassword: store.setPassword,
    refreshSession: store.refreshSession,
    cancelPendingAction: store.cancelPendingAction,
  };
}
