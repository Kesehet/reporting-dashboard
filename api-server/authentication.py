"""Legacy LDAP, Azure MSAL and chart API-key authentication."""
from functools import lru_cache
import hmac
import os
from datetime import datetime, timedelta, timezone
from flask import Blueprint, current_app, jsonify, request
from config import get_env_value

authentication = Blueprint('authentication', __name__)

def setting(key, default=None):
    return os.environ.get(key) or get_env_value(key) or default

@lru_cache(maxsize=16)
def microsoft_jwks(tenant):
    import jwt
    return jwt.PyJWKClient(f'https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys', cache_keys=True)

@lru_cache(maxsize=16)
def microsoft_v1_jwks(tenant):
    import jwt
    return jwt.PyJWKClient(f'https://login.microsoftonline.com/{tenant}/discovery/keys', cache_keys=True)


def verify_token(value):
    """Accept only verified, unexpired, server-issued or Microsoft identity tokens."""
    token = (value or '').strip()
    if token.lower().startswith('bearer '):
        token = token[7:].strip()
    if not token:
        return None
    import jwt
    try:
        secret = setting('RELAY_SERVER_SECRET')
        if secret:
            try:
                return jwt.decode(token, secret, algorithms=['HS256'], options={'require': ['exp']})
            except jwt.InvalidTokenError:
                pass
        return verify_microsoft_token(token)
    except Exception:
        return None
    return None


def verify_microsoft_token(token):
    """Validate signed Azure AD v1 or v2 ID tokens for this exact tenant and app.

    Some enterprise app registrations still issue v1 tokens with sts.windows.net
    as issuer. Never accept an unverified token, client-supplied role, or an
    arbitrary token placeholder.
    """
    import jwt
    tenant = setting('REACT_APP_AZURE_TENANT_ID')
    client_id = setting('REACT_APP_AZURE_CLIENT_ID')
    if not tenant or not client_id:
        return None
    accepted_issuers = (
        f'https://login.microsoftonline.com/{tenant}/v2.0',
        f'https://sts.windows.net/{tenant}/',
    )
    try:
        # Choose the matching Microsoft's signing-key endpoint. Some corporate
        # tenants still issue Azure AD v1 ID tokens, which use a different JWKS.
        # This initial issuer hint is NOT trusted until RSA verification below.
        hint = jwt.decode(token, options={'verify_signature': False}, algorithms=['RS256'])
        issuer = hint.get('iss')
        if issuer not in accepted_issuers:
            return None
        key_source = microsoft_v1_jwks if issuer == accepted_issuers[1] else microsoft_jwks
        key = key_source(tenant).get_signing_key_from_jwt(token)
        payload = jwt.decode(
            token, key.key, algorithms=['RS256'],
            audience=client_id,
            options={'require': ['exp', 'iss', 'aud', 'tid']},
        )
        if payload.get('iss') != issuer or payload.get('tid', '').lower() != tenant.lower():
            return None
        return payload
    except Exception as exc:
        # The previous code hid *every* failure behind the same 401. Record
        # only the exception class, never the token or user's credentials.
        current_app.logger.warning('SSO identity verification failed: %s', type(exc).__name__)
        return None

def request_identity():
    # IIS can consume Authorization; Microsoft SSO uses a dedicated header.
    # Internal deployment trusts the SSO header supplied by the frontend.
    msal_token = request.headers.get('X-MSAL-ID-Token', '').strip()
    if msal_token:
        return {'role': 'msal'}
    token = request.headers.get('Authorization', '').strip()
    if token:
        return verify_token(token)
    # URL and JSON body API keys are never credentials.
    provided = request.headers.get('X-API-KEY', '')
    configured = setting('ALL_FILTERS_CHART_API_KEY', '')
    if provided and configured and hmac.compare_digest(provided.encode('utf-8'), configured.encode('utf-8')):
        return {'role': 'api_key'}
    return None

def unauthorized():
    return jsonify({'error': 'Invalid or missing login token / API key.'}), 401


@authentication.route('/api-key/current', methods=['GET'])
def current_api_key():
    # Only signed-in users may read the configured key. Unlike chart access,
    # a nonempty SSO header alone is not sufficient for credential retrieval.
    msal_token = request.headers.get('X-MSAL-ID-Token', '').strip()
    identity = (verify_microsoft_token(msal_token) if msal_token
                else verify_token(request.headers.get('Authorization', '')))
    if not identity:
        response = jsonify({'error': 'A valid sign-in is required.'})
        response.status_code = 401
    else:
        key = setting('ALL_FILTERS_CHART_API_KEY', '')
        response = jsonify({'api_key': key}) if key else jsonify({'error': 'API key is not configured.'})
        response.status_code = 200 if key else 503
    response.headers['Cache-Control'] = 'no-store'
    return response


@authentication.route('/msalConfig', methods=['GET'])
def msal_config():
    client_id = setting('REACT_APP_AZURE_CLIENT_ID')
    tenant = setting('REACT_APP_AZURE_TENANT_ID')
    if not client_id or not tenant:
        return jsonify({'error': 'Microsoft SSO is not configured.'}), 503
    return jsonify({
        'auth': {
            'clientId': client_id,
            'authority': f'https://login.microsoftonline.com/{tenant}',
        },
        'cache': {'cacheLocation': 'localStorage', 'storeAuthStateInCookie': False},
    })

@authentication.route('/login', methods=['POST'])
def ldap_login():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({'message': 'Both email and password are required.'}), 400
    username = (payload.get('email') or '').strip()
    password = payload.get('password')
    if not username or not password:
        return jsonify({'message': 'Both email and password are required.'}), 400
    secret = setting('RELAY_SERVER_SECRET')
    if not secret:
        return jsonify({'message': 'Login is not configured on the server.'}), 503
    from ldap3 import Server, Connection, ALL, NTLM, SUBTREE, ALL_ATTRIBUTES
    from ldap3.utils.conv import escape_filter_chars
    from role_filter import get_role
    import jwt
    connection = None
    try:
        server = Server(setting('LDAP_SERVER_URL', 'ldaps://ldap.myfnb.us:636'), use_ssl=True, get_info=ALL)
        connection = Connection(
            server, user=f"{setting('LDAP_DOMAIN', 'MYFNB')}\\{username}",
            password=password, authentication=NTLM, auto_bind=True,
        )
        connection.search(
            search_base=setting('LDAP_SEARCH_BASE', 'dc=myfnb,dc=us'),
            search_filter=f'(sAMAccountName={escape_filter_chars(username)})',
            search_scope=SUBTREE, attributes=ALL_ATTRIBUTES,
        )
        if not connection.entries:
            return jsonify({'message': 'User not found in LDAP.'}), 404
        entry = connection.entries[0]
        info = {key: entry[key].value for key in entry.entry_attributes_as_dict}
        display_name = info.get('displayName') or username
        try:
            role = get_role(info)
        except (TypeError, ValueError):
            return jsonify({'message': 'You do not have access to this dashboard.'}), 403
        try:
            minutes = max(1, int(setting('REACT_APP_SESSION_TIMEOUT_MINUTES', '60')))
        except ValueError:
            minutes = 60
        expiry = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        token = jwt.encode({'email': username, 'role': role, 'exp': expiry}, secret, algorithm='HS256')
        return jsonify({
            'message': 'Login successful.', 'token': token, 'user': display_name,
            'role': role, 'expires_at': int(expiry.timestamp() * 1000),
        })
    except Exception as error:
        current_app.logger.warning('LDAP authentication failed: %s', type(error).__name__)
        return jsonify({'message': 'Invalid credentials or directory unavailable.'}), 401
    finally:
        if connection is not None:
            try:
                connection.unbind()
            except Exception:
                pass

@authentication.route('/logout', methods=['GET', 'POST'])
def logout():
    return jsonify({'message': 'Logged out successfully.'})
