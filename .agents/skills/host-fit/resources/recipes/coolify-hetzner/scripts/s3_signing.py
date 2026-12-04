"""Sign one path-style S3 request or a temporary GET link with explicit credentials."""
from datetime import datetime, timezone
import hashlib
import hmac
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request


def signature(private, region, stamp, canonical):
    day = stamp[:8]
    scope = day+'/'+region+'/s3/aws4_request'
    message = 'AWS4-HMAC-SHA256\n'+stamp+'\n'+scope+'\n'+hashlib.sha256(canonical.encode()).hexdigest()
    key = ('AWS4'+private).encode()
    for part in (day, region, 's3', 'aws4_request'):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return hmac.new(key, message.encode(), hashlib.sha256).hexdigest()


class S3:
    def __init__(self, endpoint, region, credentials):
        self.endpoint = endpoint
        self.region = region
        self.access, self.private = credentials

    def request(self, method, bucket, key='', *, body=None, headers=None, query=None, issued=None, expires=None):
        stamp = issued or datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        scope = stamp[:8]+'/'+self.region+'/s3/aws4_request'
        credential = self.access+'/'+scope
        path = '/'+quote(bucket, safe='')+('/'+quote(key, safe='/') if key else '')
        params = dict(query or {})
        fields = {'host':urlsplit(self.endpoint).netloc, **(headers or {})}
        if expires is None:
            payload = hashlib.sha256(body or b'').hexdigest()
            fields.update({'x-amz-date':stamp, 'x-amz-content-sha256':payload})
        else:
            payload = 'UNSIGNED-PAYLOAD'
            params.update({'X-Amz-Algorithm':'AWS4-HMAC-SHA256', 'X-Amz-Credential':credential,
                           'X-Amz-Date':stamp,'X-Amz-Expires':str(expires),'X-Amz-SignedHeaders':'host'})
        names = ';'.join(sorted(fields))
        header_text = ''.join(k+':'+fields[k]+'\n' for k in sorted(fields))
        query_text = urlencode(sorted(params.items()),quote_via=quote,safe='~')
        canonical = '\n'.join([method,path,query_text,header_text,names,payload])
        digest = signature(self.private,self.region,stamp,canonical)
        if expires is None:
            fields['Authorization'] = f'AWS4-HMAC-SHA256 Credential={credential}, SignedHeaders={names}, Signature={digest}'
        else:
            query_text += '&X-Amz-Signature='+digest
        return Request(self.endpoint+path+('?'+query_text if query_text else ''),method=method,headers=fields,data=body)
