# Локальная проверка эмбеддингов

Python 3.12. Из корня репозитория в отдельном окружении выполните

```sh
python -m pip install -r backend/requirements.txt -r experiments/embeddings/requirements.txt
PYTHONPATH=backend python experiments/embeddings/benchmark.py /mnt/models/1 --repeats 20
```

Команда ожидает подготовленный локальный каталог. Для воспроизведения E5-small на машине с сетью можно собрать его так

```sh
set -eu
rev=614241f622f53c4eeff9890bdc4f31cfecc418b3
dir=/mnt/models/1
mkdir "$dir"
mkdir "$dir/1_Pooling"
for file in model.safetensors config.json tokenizer.json tokenizer_config.json special_tokens_map.json modules.json 1_Pooling/config.json sentence_bert_config.json; do
  curl -fsSL "https://huggingface.co/intfloat/multilingual-e5-small/resolve/$rev/$file" -o "$dir/$file"
done
printf '%s  %s\n' 1a55775f53449dac10a2bcbc312469fac40b96d53198c407081a831f81c98477 "$dir/model.safetensors" | sha256sum -c -
```

Сверьте также digest всего профиля с [отчётом](../../qa/reports/embedding-models-research.md). Веса храните за пределами git. Передайте каталог только для чтения. Скачивания при обработке запроса нет. Для других кандидатов используйте отдельные каталоги, ревизии из `benchmark.py`, штатный набор файлов Sentence Transformers и `--model intfloat/multilingual-e5-base` или `--model BAAI/bge-m3`. Не используйте произвольные Python-модули и pickle.

Измеряются создание SentenceEncoder, затем после разогрева кодирование одиночного вопроса и четырёх фрагментов вместе. Нормализация L2, float32, проверка размерности, порядка и нормы. Ограничение прогона 512 токенов вместе с префиксом и специальными токенами. Превышение останавливает прогон, автоматической обрезки нет. Cosine вычисляется локально. Фикстуры имитируют уже извлечённый текст и не содержат Q2. Модели не нужны для быстрых тестов

```sh
PYTHONPATH=backend:. python -m pytest experiments/embeddings backend/tests/test_gamma_pipeline.py -q
```
