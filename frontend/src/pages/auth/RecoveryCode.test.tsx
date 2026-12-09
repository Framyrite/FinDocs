import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import recoveryFixture from "../../../../qa/contracts/fixtures/recovery_code_response.json";
import { RecoveryCode } from "./RecoveryCode";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("требует подтвердить сохранение и не считает копирование подтверждением", async () => {
  const user = userEvent.setup();
  const copy = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  const confirm = vi.fn();

  render(
    <RecoveryCode code={recoveryFixture.recovery_code} onConfirm={confirm} />,
  );

  expect(screen.getByRole("button", { name: "Продолжить" })).toBeDisabled();

  await user.click(screen.getByRole("button", { name: "Скопировать код" }));

  expect(copy).toHaveBeenCalledWith(recoveryFixture.recovery_code);
  expect(screen.getByRole("status")).toHaveTextContent("Код скопирован.");
  expect(screen.getByRole("button", { name: "Продолжить" })).toBeDisabled();

  await user.click(screen.getByLabelText("Код восстановления сохранён"));
  await user.click(screen.getByRole("button", { name: "Продолжить" }));

  expect(confirm).toHaveBeenCalledTimes(1);
});

it("при отказе Clipboard оставляет код для ручного копирования", async () => {
  const user = userEvent.setup();

  vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(
    new Error("unavailable"),
  );

  render(
    <RecoveryCode code={recoveryFixture.recovery_code} onConfirm={vi.fn()} />,
  );

  await user.click(screen.getByRole("button", { name: "Скопировать код" }));

  expect(screen.getByRole("status")).toHaveTextContent(
    "Выделите код и скопируйте вручную.",
  );
  expect(screen.getByText(recoveryFixture.recovery_code)).toBeInTheDocument();
});

it("предупреждает до подтверждения, включая состояние после копирования", async () => {
  const user = userEvent.setup();

  vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();

  render(
    <RecoveryCode code={recoveryFixture.recovery_code} onConfirm={vi.fn()} />,
  );

  const unload = () => {
    const event = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  };

  expect(unload()).toBe(true);

  await user.click(screen.getByRole("button", { name: "Скопировать код" }));
  expect(unload()).toBe(true);

  await user.click(screen.getByLabelText("Код восстановления сохранён"));
  expect(unload()).toBe(false);

  await user.click(screen.getByLabelText("Код восстановления сохранён"));
  expect(unload()).toBe(true);
});

it("удаляет предупреждение при размонтировании", () => {
  const { unmount } = render(
    <RecoveryCode code={recoveryFixture.recovery_code} onConfirm={vi.fn()} />,
  );

  unmount();

  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);

  expect(event.defaultPrevented).toBe(false);
});
