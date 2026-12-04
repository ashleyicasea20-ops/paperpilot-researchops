"""Validate source text and vector values at their actual float32 precision."""
import math
import struct
from app.embeddings.errors import EmbeddingError

DIMENSIONS=1024

def inputs(texts,settings):
    if len(texts)>settings.max_chunks:
        raise EmbeddingError("embedding_input_limit_exceeded",413)
    total=0
    for text in texts:
        if not isinstance(text,str) or not text.strip():
            raise EmbeddingError("embedding_source_expired")
        try: size=len(text.encode("utf-8"))
        except UnicodeError: raise EmbeddingError("embedding_input_limit_exceeded",413) from None
        total+=size
        if size>settings.max_input_bytes or total>settings.max_total_input_bytes:
            raise EmbeddingError("embedding_input_limit_exceeded",413)

def vector(value):
    if not isinstance(value,(list,tuple)) or len(value)!=DIMENSIONS:
        raise EmbeddingError("embedding_provider_invalid_response",502)
    converted=[]
    for item in value:
        if type(item) not in (int,float):
            raise EmbeddingError("embedding_provider_invalid_response",502)
        try:
            number=float(item)
            if not math.isfinite(number): raise ValueError()
            number=struct.unpack("!f",struct.pack("!f",number))[0]
            if not math.isfinite(number): raise ValueError()
        except (OverflowError,ValueError,struct.error):
            raise EmbeddingError("embedding_provider_invalid_response",502) from None
        converted.append(number)
    if not any(converted) or math.fsum(x*x for x in converted)<=0:
        raise EmbeddingError("embedding_provider_invalid_response",502)
    return converted

def response(payload,count,model):
    if not isinstance(payload,dict) or payload.get("model")!=model or payload.get("object")!="list":
        raise EmbeddingError("embedding_provider_invalid_response",502)
    rows=payload.get("data")
    if not isinstance(rows,list) or len(rows)!=count:
        raise EmbeddingError("embedding_provider_invalid_response",502)
    result=[None]*count
    for row in rows:
        if not isinstance(row,dict) or row.get("object")!="embedding":
            raise EmbeddingError("embedding_provider_invalid_response",502)
        index=row.get("index")
        if type(index) is not int or not 0<=index<count or result[index] is not None:
            raise EmbeddingError("embedding_provider_invalid_response",502)
        result[index]=vector(row.get("embedding"))
    return result
