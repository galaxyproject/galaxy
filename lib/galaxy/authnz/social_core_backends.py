"""
Galaxy variants of PSA's provider backends.

Keep ``OpenIdConnect`` in the class names: ``PSAAuthnz._is_oidc_backend`` matches on it.
"""

from social_core.backends.cesid import CesidOpenIdConnect
from social_core.backends.egi_checkin import EGICheckinOpenIdConnect
from social_core.backends.einfracz import EInfraCZOpenIdConnect
from social_core.backends.elixir import ElixirOpenIdConnect
from social_core.backends.globus import GlobusOpenIdConnect
from social_core.backends.google_openidconnect import GoogleOpenIdConnect
from social_core.backends.helmholtz import HelmholtzOpenIdConnect
from social_core.backends.lifescience import LifeScienceOpenIdConnect
from social_core.backends.nfdi import InfraproxyOpenIdConnect
from social_core.backends.okta_openidconnect import OktaOpenIdConnect

from galaxy.authnz.oauth import RefreshTokenClientAuthMixin


class GalaxyCesidOpenIdConnect(RefreshTokenClientAuthMixin, CesidOpenIdConnect):
    pass


class GalaxyEGICheckinOpenIdConnect(RefreshTokenClientAuthMixin, EGICheckinOpenIdConnect):
    pass


class GalaxyEInfraCZOpenIdConnect(RefreshTokenClientAuthMixin, EInfraCZOpenIdConnect):
    pass


class GalaxyElixirOpenIdConnect(RefreshTokenClientAuthMixin, ElixirOpenIdConnect):
    pass


class GalaxyGlobusOpenIdConnect(RefreshTokenClientAuthMixin, GlobusOpenIdConnect):
    pass


class GalaxyGoogleOpenIdConnect(RefreshTokenClientAuthMixin, GoogleOpenIdConnect):
    pass


class GalaxyHelmholtzOpenIdConnect(RefreshTokenClientAuthMixin, HelmholtzOpenIdConnect):
    pass


class GalaxyInfraproxyOpenIdConnect(RefreshTokenClientAuthMixin, InfraproxyOpenIdConnect):
    pass


class GalaxyLifeScienceOpenIdConnect(RefreshTokenClientAuthMixin, LifeScienceOpenIdConnect):
    pass


class GalaxyOktaOpenIdConnect(RefreshTokenClientAuthMixin, OktaOpenIdConnect):
    pass
