"""Read-only bounded suitability audit of downloaded public benchmark files."""
import collections
import csv
import datetime
import hashlib
import io
import json
import math
import pathlib
import zipfile

import openpyxl

ROOT = pathlib.Path(__file__).resolve().parent


def summarize(rows):
    header = [str(x) for x in rows[0]]
    body = rows[1:]
    columns = []
    for i, label in enumerate(header):
        values = [row[i] if i < len(row) else None for row in body]
        nonempty = [x for x in values if x is not None and x != ""]
        unique = collections.Counter(map(str, nonempty))
        numeric = []
        for value in nonempty:
            try:
                numeric.append(float(value))
            except (TypeError, ValueError):
                pass
        col = dict(label=label, missing=len(values)-len(nonempty), unique=len(unique), changes=sum(a!=b for a,b in zip(values,values[1:])))
        if numeric:
            finite = [x for x in numeric if math.isfinite(x)]
            col.update(numeric=len(numeric), nonfinite=len(numeric)-len(finite), minimum=min(finite), maximum=max(finite))
        if len(unique)<=12:
            col['counts']=dict(unique)
        columns.append(col)
    return dict(rows=len(body), columns=columns, first=body[0], last=body[-1])


report={}
with zipfile.ZipFile(ROOT/'WDSEventDB.zip') as archive:
    for name in archive.namelist():
        if name.endswith('.xlsx') and not name.startswith('__MACOSX/'):
            payload = archive.read(name)
            workbook = openpyxl.load_workbook(io.BytesIO(payload), read_only=True, data_only=False)
            item = dict(sha256=hashlib.sha256(payload).hexdigest(),sheets={})
            for sheet in workbook:
                rows=list(sheet.values)
                item['sheets'][sheet.title]=summarize(rows)
            report[name]=item

with (ROOT/'BATADAL_dataset03.csv').open(newline='') as source:
    rows=list(csv.reader(source))
report['BATADAL_dataset03.csv']=summarize(rows)
timestamps=[datetime.datetime.strptime(row[0],'%d/%m/%y %H') for row in rows[1:]]
report['BATADAL_dataset03.csv']['cadence_seconds']=dict(collections.Counter(str((b-a).total_seconds()) for a,b in zip(timestamps,timestamps[1:])))
(ROOT/'small_dataset_audit.json').write_text(json.dumps(report,indent=2,default=str),encoding='utf-8')
for name,item in report.items():
    if 'sheets' in item:
        print(name, [(sheet, data['rows'], [x['label'] for x in data['columns']]) for sheet,data in item['sheets'].items()])
    else:
        print(name,item['rows'],item['cadence_seconds'])
        print([x for x in item['columns'] if x['label'].startswith('S_')])
