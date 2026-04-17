import os
import pandas as pd
import requests
from tqdm import tqdm  # Для отображения прогресса

# Параметры
csv_file = "photos_with_taxonomy.csv"
url_column = "image_url"
output_dir = "photos"

# Создаем папку для сохранения, если её ещё нет
os.makedirs(output_dir, exist_ok=True)

# Загружаем CSV
df = pd.read_csv(csv_file)

# Проверка на наличие столбца с URL
if url_column not in df.columns:
    raise ValueError(f"Столбец '{url_column}' не найден в CSV-файле.")

# Итерация по ссылкам
for i, (index, row) in enumerate(tqdm(df.iterrows(), total=len(df)), start=1):
    image_url = row[url_column]
    sard_id = f"sard-id-{(i-1)//1000 + 1}"
    sard_dir = os.path.join(output_dir, sard_id)
    os.makedirs(sard_dir, exist_ok=True)
    
    # Генерация имени файла
    filename = os.path.join(sard_dir, f"image_{i}.jpg")
    
    # Вывод текущей ссылки
    print(f"Скачивание: {image_url}")

    # Скачивание изображения
    try:
        response = requests.get(image_url, timeout=10)
        response.raise_for_status()
        
        # Проверка типа контента
        content_type = response.headers.get("Content-Type", "")
        if "image" not in content_type:
            print(f"Пропущено: {image_url} (не является изображением, тип контента: {content_type})")
            continue
        
        # Сохраняем файл
        with open(filename, "wb") as f:
            f.write(response.content)
    except Exception as e:
        print(f"Ошибка при скачивании {image_url}: {e}")
