import { mkdir, readFile, writeFile } from "node:fs/promises";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import openapiTS, { astToString, COMMENT_HEADER } from "openapi-typescript";
import { format, resolveConfig } from "prettier";

// Пути считаем от этого файла, а не от текущей папки терминала.
const schemaUrl = new URL("../../../docs/mvp2.0/openapi.yaml", import.meta.url);
const outputPath = fileURLToPath(
  new URL("../../src/types/api.gen.ts", import.meta.url),
);

async function main() {
  const args = process.argv.slice(2);
  if (args.length > 1 || (args.length === 1 && args[0] !== "--check")) {
    throw new Error("Допустимый аргумент: --check");
  }

  // Генерируем весь контракт, включая будущие beta/gamma-схемы.
  // Наличие типов не включает соответствующие функции в интерфейсе.
  const ast = await openapiTS(schemaUrl, {
    silent: true,
    // В details разрешены поля, зависящие от кода ошибки.
    // Их значения проверяем перед использованием.
    emptyObjectsUnknown: true,
  });
  const prettierConfig = await resolveConfig(outputPath);
  const expected = await format(
    `${COMMENT_HEADER}// Источник: docs/mvp2.0/openapi.yaml. Обновление: npm run api:generate.\n${astToString(ast)}`,
    { ...prettierConfig, parser: "typescript", endOfLine: "lf" },
  );

  if (args[0] === "--check") {
    let actual;
    try {
      actual = await readFile(outputPath, "utf8");
    } catch (error) {
      if (error.code !== "ENOENT") throw error;
      throw new Error(
        "Не найден src/types/api.gen.ts. Выполните npm run api:generate и добавьте файл в коммит.",
      );
    }

    // Git в Windows может заменить LF на CRLF. Это не изменение типов.
    // Проверка ничего не перезаписывает: расхождение должно останавливать build/CI.
    if (actual.replace(/\r\n/g, "\n") !== expected) {
      throw new Error(
        "src/types/api.gen.ts не соответствует OpenAPI. Выполните npm run api:generate и добавьте обновлённый файл в коммит.",
      );
    }
    console.log("Типы API соответствуют docs/mvp2.0/openapi.yaml.");
    return;
  }

  await mkdir(dirname(outputPath), { recursive: true });
  await writeFile(outputPath, expected, "utf8");
  console.log("Обновлён src/types/api.gen.ts.");
}

main().catch((error) => {
  console.error(error instanceof Error ? error.message : String(error));
  process.exitCode = 1;
});
