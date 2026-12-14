#!/usr/bin/env python
"""
Rewrite every value of the database vault with the first of its encryption keys.

Values written by Galaxy releases before 26.2 are not bound to their key. This binds them, so
``allow_unbound_values: false`` can be set in the vault configuration afterwards. It also
re-encrypts values written with the older encryption keys, which can then be removed.
"""

import argparse
import os
import sys

sys.path.insert(1, os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir, "lib")))

import galaxy.config
from galaxy.model.mapping import init_models_from_config
from galaxy.security.vault import (
    DatabaseVault,
    VaultFactory,
    VaultReencryptionException,
)
from galaxy.util.script import (
    app_properties_from_args,
    populate_config_args,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    populate_config_args(parser)
    args = parser.parse_args(argv)
    config = galaxy.config.Configuration(**app_properties_from_args(args))
    vault_config = VaultFactory.load_vault_config(config.vault_config_file)
    if not vault_config or vault_config.get("type") != "database":
        sys.exit(f"{config.vault_config_file} does not configure a database vault.")
    sa_session = init_models_from_config(config).context
    vault = DatabaseVault(sa_session, vault_config)
    try:
        count = vault.reencrypt_secrets()
    except VaultReencryptionException as e:
        print("None of the encryption keys decrypts the values at these keys:", file=sys.stderr)
        for key in e.keys:
            print(f"  {key}", file=sys.stderr)
        sys.exit("Nothing was re-encrypted. Add the missing encryption keys, or delete these rows, and run this again.")
    print(f"Re-encrypted {count} vault values.")


if __name__ == "__main__":
    main()
