import csv

with open('photos_with_taxonomy.csv', mode='r', encoding='utf-8') as infile:
    reader = csv.reader(infile)
    rows = [row for row in reader]

with open('photos_with_taxonomy.csv', mode='w', encoding='utf-8', newline='') as outfile:
    writer = csv.writer(outfile)
    
    for row in rows:
        row = [cell.replace("'", '"') for cell in row]
        writer.writerow(row)
