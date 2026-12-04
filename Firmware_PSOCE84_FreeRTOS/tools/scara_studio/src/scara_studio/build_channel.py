"""Identity of the Studio-hosted SFC operator-test build channel.

The build permits explicitly confirmed runs through a selected allowlisted
backend. This setting is not commissioning evidence or target verification.
"""

SFC_OPERATOR_TEST_AUTHORIZED = True
SFC_OPERATOR_TEST_BACKENDS = frozenset({"direct_psoc", "codesys"})
BUILD_CHANNEL_LABEL = "Studio-hosted SFC operator test"

# Compatibility values for older Direct-only integrations. The application
# uses the explicit operator-test allowlist above.
DIRECT_SFC_COMMISSIONING = True
SFC_COMMISSIONING_BACKEND = "direct_psoc"
