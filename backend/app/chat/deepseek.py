"""Fixed HTTPS DeepSeek JSON completion, streamed size bounds, zero retries."""
import json
import httpx
from app.chat.config import ChatError


def json_object(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate key')
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Nonfinite JSON')))


class DeepSeekProvider:
    def __init__(self, settings, *, transport=None):
        settings.require_enabled()
        self.settings, self.transport = settings, transport

    async def complete(self, messages):
        cfg = self.settings
        cfg.require_enabled()
        body = json.dumps(dict(model=cfg.model, messages=messages, stream=False,
            thinking={'type':'disabled'}, response_format={'type':'json_object'},
            max_tokens=cfg.max_output_tokens), ensure_ascii=False, separators=(',', ':')).encode('utf8')
        if len(body)>cfg.max_request_bytes:
            raise ChatError('qa_request_limit', 413)
        try:
            async with httpx.AsyncClient(verify=True, trust_env=False, follow_redirects=False,
                timeout=cfg.request_timeout_seconds, transport=self.transport,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=0)) as client:
                from app.admission.providers import require_attempt
                require_attempt('chat')
                async with client.stream('POST', 'https://api.deepseek.com/chat/completions',
                    headers={'Authorization':'Bearer '+cfg.api_key.get_secret_value(),
                        'Content-Type':'application/json', 'Accept-Encoding':'identity'}, content=body) as response:
                    if response.status_code!=200:
                        code, status = ('qa_provider_rate_limited',429) if response.status_code==429 else ('qa_provider_unavailable',503)
                        raise ChatError(code,status)
                    if response.headers.get('content-encoding','identity').lower()!='identity':
                        raise ChatError('qa_provider_invalid_response',502)
                    raw=bytearray()
                    async for part in response.aiter_bytes(chunk_size=4096):
                        if len(raw)+len(part)>cfg.max_response_bytes:
                            raise ChatError('qa_provider_invalid_response',502)
                        raw.extend(part)
                    payload=json_object(raw)
                    choices=payload['choices']
                    if not isinstance(choices,list) or len(choices)!=1 or choices[0]['finish_reason']!='stop':
                        raise ValueError('Invalid completion')
                    message=choices[0]['message']
                    if not isinstance(message,dict) or message.get('tool_calls') or not isinstance(message['content'],str):
                        raise ValueError('Invalid message')
                    from app.admission.providers import record_usage
                    record_usage(payload.get('usage'))
                    return message['content']
        except ChatError:
            raise
        except httpx.TimeoutException:
            raise ChatError('qa_provider_timeout',504) from None
        except httpx.TransportError:
            raise ChatError('qa_provider_unavailable',503) from None
        except (ValueError,KeyError,TypeError,IndexError,UnicodeError,RecursionError):
            raise ChatError('qa_provider_invalid_response',502) from None
