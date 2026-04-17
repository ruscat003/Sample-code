import requests
import pandas as pd

# Чтение токена из файла yandex_token.txt
with open('yandex_token.txt', 'r') as file:
    TOKEN = file.read().strip()

API_BASE_URL = 'https://cloud-api.yandex.net/v1/disk/resources'


def file_exists(file_path):
    """Проверяет, существует ли файл по указанному пути на Yandex Disk."""
    headers = {
        'Authorization': f'OAuth {TOKEN}'
    }
    response = requests.get(f'{API_BASE_URL}?path={file_path}', headers=headers)
    return response.status_code == 200


def copy_file(file_path, destination_path):
    """Копирует файл из одного места в другое на Yandex Disk."""
    headers = {
        'Authorization': f'OAuth {TOKEN}'
    }
    params = {
        'from': file_path,
        'path': destination_path
    }
    response = requests.post(f'{API_BASE_URL}/copy', headers=headers, params=params)
    if response.status_code == 201:
        print(f'File copied successfully from {file_path} to {destination_path}')
    else:
        print(f'Error copying file: {response.json()}')


def copy_files_from_csv(csv_file_path, destination_folder, start_row):
    """Читает пути из CSV файла и копирует их в указанную папку на Yandex Disk с новым именем."""
    df = pd.read_csv(csv_file_path)
    file_list = df.iloc[:, 0].tolist()

    index = start_row  # Начинаем с указанной строки

    while index < len(file_list):
        try:
            file_path = file_list[index]

            # Добавляем префикс disk:/, если его нет
            if not file_path.startswith('disk:/'):
                file_path = f'disk:/{file_path}'

            # Определяем конечный путь (номер строки + расширение файла)
            file_extension = file_path.split('.')[-1]
            destination_path = f'{destination_folder}/{index + 2}.{file_extension}'

            # Проверяем, существует ли файл
            if file_exists(destination_path):
                index += 1  # Если файл уже есть, переходим к следующему
                continue

            # Пытаемся скопировать файл
            copy_file(file_path, destination_path)
            index += 1  # Увеличиваем индекс только при успешном копировании

        except Exception as e:
            index += 1  # Увеличиваем индекс даже при ошибке
            print(f'Error processing file {file_path}: {e}. Skipping to next.')

    # for index, file_path in enumerate(file_list[start_row:], start=start_row):
    #     try:
    #         # Добавляем префикс disk:/ если его нет
    #         if not file_path.startswith('disk:/'):
    #             file_path = f'disk:/{file_path}'

    #         # Определяем конечный путь для копирования (номер строки + расширение исходного файла)
    #         file_extension = file_path.split('.')[-1]
    #         destination_path = f'{destination_folder}/{index + 2}.{file_extension}'

    #         # Проверка наличия файла в целевой папке
    #         if file_exists(destination_path):
    #             print(f'File already exists: {destination_path}. Skipping.')
    #             continue
            
    #         # Копируем файл, если его нет в целевой папке
    #         copy_file(file_path, destination_path)
    #     except Exception as e:
    #         print(f'Error processing file {file_path}: {e}. Skipping to next.')
            
            
# Пример использования
csv_file_path = 'cleaned_photos_with_taxonomy_final.csv'
destination_folder = 'disk:/FINAL_2'
start_row = 0  # Укажите номер строки, с которой нужно начать (0 по умолчанию)

copy_files_from_csv(csv_file_path, destination_folder, start_row)
