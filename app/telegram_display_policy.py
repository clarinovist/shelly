"""Versioned chat display boundary. Never re-send unversioned message contents.

Version 2 is emitted by the operational-only server renderer. Database rows are
internal, not client input; the version is not an authorization credential.
"""
DISPLAY_POLICY = 2
LEGACY_NOTICE = ('Pesan lama tidak ditampilkan. Kirim /start untuk menu terbaru. '
                 'Data yang sudah tersimpan tidak diubah.')


def audience(c, bot, user_id):
    if c.execute('''SELECT 1 FROM telegram_owners WHERE telegram_id=? AND active=1
                    AND confirmed IS NOT NULL AND verified_bot=?''', (user_id, bot)).fetchone():
        return 'owner'
    if c.execute('SELECT 1 FROM production_operators WHERE telegram_id=? AND active=1', (user_id,)).fetchone():
        return 'operator'
    return 'unregistered'


def message(c, bot, user_id, body, public=False):
    return {'method': 'sendMessage', 'body': body, 'public': public,
            'display_policy': DISPLAY_POLICY, 'audience': audience(c, bot, user_id)}


def for_dispatch(c, bot, user_id, payload):
    """Return a safe payload or None. Role/destination checks run on every retry."""
    if not isinstance(payload, dict) or not isinstance(payload.get('body'), dict):
        return None
    body = payload['body']
    if payload.get('method') == 'answerCallbackQuery':
        callback_id = body.get('callback_query_id')
        if not isinstance(callback_id, str) or not callback_id:
            return None
        # ACKs never carry arbitrary text, URLs, or show_alert from old payloads.
        return {'method': 'answerCallbackQuery', 'body': {'callback_query_id': callback_id}, 'public': True}
    if payload.get('method') != 'sendMessage' or str(body.get('chat_id')) != user_id:
        return None
    role = audience(c, bot, user_id)
    if not payload.get('public') and role != 'operator':
        return None
    if 'display_policy' not in payload:
        # We cannot trust or recover arbitrary old renderers. Do not parse metrics
        # or infer save status; discard all old text, markup and extra body fields.
        return message(c, bot, user_id, {
            'chat_id': user_id, 'text': LEGACY_NOTICE,
            'link_preview_options': {'is_disabled': True},
        }, public=bool(payload.get('public')))
    if (type(payload['display_policy']) is not int or payload['display_policy'] != DISPLAY_POLICY
            or payload.get('audience') != role or not isinstance(body.get('text'), str)):
        return None
    return payload
