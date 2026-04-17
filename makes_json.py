import os
import pandas as pd
import json

file_path = "cleaned_photos_with_taxonomy_final.csv"
output_dir = "json_old"

if not os.path.exists(output_dir):
    os.makedirs(output_dir)

df = pd.read_csv(file_path)


def replace_question_answer(data):
    if not isinstance(data, str):  
        return []
    try:
        items = json.loads(data.replace('""', '"'))
        result = []
        for item in items:
            if "question" in item:
                result.append({"from": "human", "value": item["question"]})
            if "answer" in item:
                result.append({"from": "gpt", "value": item["answer"]})
        return result
    except (json.JSONDecodeError, TypeError):
        return [] 


for index, row in df.iterrows():
    taxonomy_data = replace_question_answer(row['taxonomy'])
    answer_data = replace_question_answer(row['answer'])

    combined_data = taxonomy_data + answer_data
    if not combined_data:
        continue
    json_file_path = os.path.join(output_dir, f"{index + 2}.json")
    with open(json_file_path, 'w', encoding='utf-8') as json_file:
        json.dump(combined_data, json_file, ensure_ascii=False)