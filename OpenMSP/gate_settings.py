import os

from OpenMSP.settings import *  # noqa: F403

# Shim dei gate a navigatore: DB in copia, host aperti. Il 2FA resta quello del progetto,
# perche' con AUTH_2FA = False il menu reversa 'two_factor:' e la pagina va in 500.
DATABASES['default']['NAME'] = os.environ['GATE_DB']  # noqa: F405
ALLOWED_HOSTS = ['*']  # noqa: F405
