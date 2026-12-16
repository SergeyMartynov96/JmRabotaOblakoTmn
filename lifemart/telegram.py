import base64
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag
EXPECTED_USERNAME = 'JmReport1_bot'

class BotError(RuntimeError):

    def __init__(self, message, *, delivery_state='unknown', details=None):
        super().__init__(message)
        self.delivery_state = delivery_state
        self.details = details

class BotClient:
    METHODS = {'copyMessages', 'getMe', 'getWebhookInfo', 'getUpdates', 'sendMessage', 'sendMediaGroup'}

    def __init__(self, token):
        if not token:
            raise BotError('TELEGRAM_BOT_TOKEN must be configured in Actions Secrets')
        self._token = token

    def api(self, method, params=None, timeout=35):
        if method not in self.METHODS:
            raise BotError('Unapproved Telegram method')
        request = urllib.request.Request('https://api.telegram.org/bot' + self._token + '/' + method, data=json.dumps(params or {}, ensure_ascii=False).encode(), headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            raise BotError('Telegram ' + method + ' HTTP ' + str(exc.code)) from None
        except Exception as exc:
            raise BotError('Telegram ' + method + ' transport failure (' + type(exc).__name__ + ')') from None
        if not payload.get('ok'):
            raise BotError('Telegram ' + method + ' rejected (' + str(payload.get('error_code', 'unknown')) + ')')
        return payload['result']

    def identity(self):
        me = self.api('getMe')
        if not me.get('is_bot') or me.get('username', '').casefold() != EXPECTED_USERNAME.casefold():
            raise BotError('The configured token belongs to a different bot')
        return me

def _key(token):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b'lifemart-telegram-private-recipient-v1').derive(token.encode())

def decrypt_recipient(token, bot_id, envelope):
    if envelope.get('version') != 1 or envelope.get('bot_id') != bot_id:
        raise BotError('Recipient binding does not match this bot')
    try:
        nonce = base64.b64decode(envelope['nonce'], validate=True)
        data = AESGCM(_key(token)).decrypt(nonce, base64.b64decode(envelope['ciphertext'], validate=True), ('lifemart-recipient-v1:' + str(bot_id)).encode())
        payload = json.loads(data)
    except (InvalidTag, ValueError, KeyError, TypeError):
        raise BotError('Recipient binding cannot be authenticated with this token') from None
    ident = payload.get('chat_id')
    if payload.get('chat_type') != 'private' or type(ident) is not int or ident <= 0:
        raise BotError('Recipient binding is not a private chat')
    return ident
