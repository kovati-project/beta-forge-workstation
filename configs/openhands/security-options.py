"""
Replaces openhands/security/options.py of the openhands:0.59 image (#217); mounted
by docker/compose.codegen.yml. Re-check it on an OpenHands upgrade.

The only change from upstream is the "invariant" entry. Upstream's analyzer starts an
openhands-invariant-server container and publishes its port on every host address
(0.0.0.0 and ::), and no setting changes that. It does not work here anyway: it then
looks for that server on localhost, which inside the openhands container is not the
host.
"""
from openhands.security.analyzer import SecurityAnalyzer
from openhands.security.grayswan.analyzer import GraySwanAnalyzer
from openhands.security.llm.analyzer import LLMRiskAnalyzer


class DisabledInvariantAnalyzer(SecurityAnalyzer):
    """Fails the conversation instead of starting the container.

    The entry has to stay: OpenHands falls back to the base SecurityAnalyzer for an
    unknown name, and with that one, confirmation mode never asks for confirmation.
    """

    def __init__(self) -> None:
        raise RuntimeError(
            'The Invariant security analyzer is disabled on this workstation (#217): '
            'it publishes a port to the LAN. Choose another analyzer under Settings.'
        )


SecurityAnalyzers: dict[str, type[SecurityAnalyzer]] = {
    'invariant': DisabledInvariantAnalyzer,
    'llm': LLMRiskAnalyzer,
    'grayswan': GraySwanAnalyzer,
}
