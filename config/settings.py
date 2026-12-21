import environ
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env()
# Lê .env se existir (desenvolvimento). Em produção, variáveis vêm do Docker/Portainer.
_env_file = os.path.join(BASE_DIR, '.env')
if os.path.isfile(_env_file):
    environ.Env.read_env(_env_file)

SECRET_KEY = env('SECRET_KEY', default='django-insecure-mude-em-producao')
DEBUG = env.bool('DEBUG', default=False)
ALLOWED_HOSTS = env.list('ALLOWED_HOSTS', default=['*'])

# Origens confiáveis para CSRF (obrigatório em Django 4+ com proxy reverso)
# Ex: https://iptv.seudominio.com,http://192.168.1.100:8080
CSRF_TRUSTED_ORIGINS = env.list('CSRF_TRUSTED_ORIGINS', default=[])

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.postgres',
    'rest_framework',
    'rest_framework.authtoken',
    'clientes',
    'listas',
    'financeiro',
    'api',
    'usuarios',
    'conferencia',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'conferencia.context_processors.divergencias',
                'financeiro.context_processors.comprovantes',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

if env.bool('USE_SQLITE', default=False):
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': env('DB_NAME', default='iptv'),
            'USER': env('DB_USER', default='postgres'),
            'PASSWORD': env('DB_PASSWORD', default=''),
            'HOST': env('DB_HOST', default='localhost'),
            'PORT': env('DB_PORT', default='5432'),
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'pt-br'
TIME_ZONE = 'America/Sao_Paulo'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

LOGIN_URL = '/login/'
LOGIN_REDIRECT_URL = '/'
LOGOUT_REDIRECT_URL = '/login/'

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.TokenAuthentication',
        'rest_framework.authentication.SessionAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
    ],
}

# Token fixo para o agente WhatsApp (alternativa simples ao token por usuário)
API_TOKEN_WHATSAPP = env('API_TOKEN_WHATSAPP', default='')

# Chave da API do knewcms, usada só para consultar os acessos
WWPANEL_API_TOKEN = env('WWPANEL_API_TOKEN', default='')

# Token da API do revendedor do BIT (começa com bit_), usado só para consultar os acessos
BIT_API_TOKEN = env('BIT_API_TOKEN', default='')

# Comprovantes recebidos pelo WhatsApp (Chatwoot → n8n → /api/v1/comprovantes/)
# Com False (padrão), todo comprovante espera aprovação na tela Comprovantes.
# Com True, dá baixa sozinho quando tudo confere (valor fecha exato, recebedor certo, data recente).
COMPROVANTE_BAIXA_AUTOMATICA = env.bool('COMPROVANTE_BAIXA_AUTOMATICA', default=False)
# Nomes, CPF/CNPJ ou chaves Pix de quem recebe, separados por vírgula. Vazio = não confere o recebedor
# (e aí nunca há baixa automática).
COMPROVANTE_RECEBEDORES = [
    v.strip() for v in env('COMPROVANTE_RECEBEDORES', default='').split(',') if v.strip()
]
# Comprovantes com data mais antiga que isso (em dias) vão para conferência.
COMPROVANTE_DIAS_MAX = env.int('COMPROVANTE_DIAS_MAX', default=5)
# Endereço público do sistema, para o link da tela de conferência na nota do Chatwoot.
URL_PUBLICA = env('URL_PUBLICA', default='https://tv.rdmon.com')

# Segurança extra em produção (quando atrás de proxy reverso como Nginx/Traefik)
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_BROWSER_XSS_FILTER = True
    SECURE_CONTENT_TYPE_NOSNIFF = True

# Créditos do BIT e IP de saída são consultados nas telas; nos testes isso fica desligado.
CONSULTAS_NA_TELA = 'test' not in sys.argv
