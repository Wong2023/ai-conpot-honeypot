"""Read GGUF metadata without loading tensor weights."""
import hashlib
import json
from pathlib import Path
import struct

ROOT=Path(__file__).resolve().parent
FORMATS={0:'B',1:'b',2:'H',3:'h',4:'I',5:'i',6:'f',7:'?',10:'Q',11:'q',12:'d'}

def inspect(path):
    with path.open('rb') as f:
        def unpack(fmt):return struct.unpack('<'+fmt,f.read(struct.calcsize('<'+fmt)))[0]
        def string():return f.read(unpack('Q')).decode('utf-8')
        def value(t):
            if t==8:return string()
            if t!=9:return unpack(FORMATS[t])
            kind,count=unpack('I'),unpack('Q')
            h=hashlib.sha256();first=[];last=[]
            for i in range(count):
                v=value(kind);b=json.dumps(v,ensure_ascii=False,separators=(',',':')).encode()
                h.update(struct.pack('<Q',len(b)));h.update(b)
                if i<3:first.append(v)
                last=(last+[v])[-3:]
            return {'element_type':kind,'count':count,'values_sha256':h.hexdigest(),'first':first,'last':last}
        assert f.read(4)==b'GGUF'
        version=unpack('I');assert version==3
        tensors,count=unpack('Q'),unpack('Q')
        metadata={}
        for _ in range(count):
            key=string();assert key not in metadata
            metadata[key]=value(unpack('I'))
        descriptions=[]
        for _ in range(tensors):
            name=string();dimensions=[unpack('Q') for _ in range(unpack('I'))]
            descriptions.append({'name':name,'dimensions':dimensions,'type':unpack('I'),'offset':unpack('Q')})
        alignment=metadata.get('general.alignment',32)
        data_offset=(f.tell()+alignment-1)//alignment*alignment
        assert all(x['offset']+data_offset<path.stat().st_size for x in descriptions)
    return {'file':str(path),'version':version,'tensor_count':tensors,'metadata':metadata,'tensors':descriptions,
            'metadata_only':True,'publisher_merge_provenance_confirmed':False,'data_offset':data_offset}

if __name__=='__main__':
    manifest=json.loads((ROOT/'gguf-manifest.json').read_text())
    result=inspect(Path(manifest['file']))
    (ROOT/'gguf-metadata.json').write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in result['metadata'].items() if not isinstance(v,dict)},indent=2))
