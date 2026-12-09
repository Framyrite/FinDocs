// Единая политика Password из OpenAPI. Состав и список утечек проверяет backend.
export const PASSWORD_MIN_LENGTH = 15;
export const PASSWORD_MAX_LENGTH = 128;
export const PASSWORD_HINT = `От ${PASSWORD_MIN_LENGTH} до ${PASSWORD_MAX_LENGTH} символов`;
export const weakPasswordMessages: Record<string, string> = {
  too_short: `Пароль должен содержать не менее ${PASSWORD_MIN_LENGTH} символов.`,
  too_long: `Пароль должен содержать не более ${PASSWORD_MAX_LENGTH} символов.`,
  compromised: "Выберите менее распространённый пароль.",
  contains_personal_data: "Пароль не должен содержать имя или email.",
};
export function getNewPasswordError(password: string): string | null {
  const length = Array.from(password).length;
  return length < PASSWORD_MIN_LENGTH
    ? weakPasswordMessages.too_short
    : length > PASSWORD_MAX_LENGTH
      ? weakPasswordMessages.too_long
      : null;
}
