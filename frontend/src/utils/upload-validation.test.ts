import { expect, it } from "vitest";
import { getUploadFileError } from "./upload-validation";
it.each([
  ["txt", 10],
  ["pdf", 50],
  ["docx", 20],
] as const)(
  "%s принимает точную границу %s МиБ и отклоняет лишний байт",
  (format, limit) => {
    const file = new File(["x"], `КОНСПЕКТ.${format.toUpperCase()}`);
    Object.defineProperty(file, "size", {
      value: limit * 1024 * 1024,
      configurable: true,
    });
    expect(getUploadFileError(file)).toBeNull();
    Object.defineProperty(file, "size", { value: limit * 1024 * 1024 + 1 });
    expect(getUploadFileError(file)).toContain(`${limit} МиБ`);
  },
);
it("не принимает нулевой PDF, макросный DOCM и двойное расширение", () => {
  expect(getUploadFileError(new File([], "empty.pdf"))).toContain("пустой");
  for (const name of ["macro.docm", "x.pdf.exe"])
    expect(getUploadFileError(new File(["x"], name))).toContain(
      "Поддерживаются",
    );
});
