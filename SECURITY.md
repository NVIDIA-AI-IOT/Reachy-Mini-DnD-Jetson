## Security

NVIDIA is dedicated to the security and trust of our software products and services, including all source code repositories managed through our organization.

If you need to report a security issue, use the contact points below. **Do not report security vulnerabilities through public GitHub issues, discussions, or pull requests.** If a potential security issue is disclosed publicly, NVIDIA maintainers may limit public discussion and redirect the reporter to the private reporting channels.

## Reporting a potential security vulnerability in an NVIDIA product

To report a potential security vulnerability in an NVIDIA product:

- Web: [Report a Security Vulnerability or NVIDIA AI Concern](https://www.nvidia.com/en-us/security/report-vulnerability/)
- Email: [psirt@nvidia.com](mailto:psirt@nvidia.com)
  - NVIDIA encourages encryption with its [public PGP key](https://www.nvidia.com/en-us/security/pgp-key/).
  - Include the affected product or driver and its version or branch, the type of vulnerability, reproduction instructions, proof-of-concept or exploit code when available, and the potential impact.

NVIDIA follows a coordinated vulnerability disclosure process. See the [NVIDIA PSIRT policies](https://www.nvidia.com/en-us/security/psirt-policies/) for details.

## NVIDIA Product Security

For security bulletins, policies, acknowledgements, and reporting resources, visit the [NVIDIA Product Security portal](https://www.nvidia.com/en-us/product-security/).

## Deployment security boundaries

The game UI is designed for an attended local-network demonstration and has no
player authentication. Use loopback binding for local access, or a trusted LAN
with appropriate access controls. Do not expose the game, robot daemon, model
server, or host bridges directly to the Internet.

The native Hermes dashboard has its own authentication. Host bridges and the
mission dashboard have separate configuration and authorization requirements;
follow their runbooks instead of treating the game UI as an authentication
boundary. Keep operator credentials outside the repository.

Model-generated instructions and retrieved documents are untrusted inputs.
The game engine owns game state, and OpenShell policies constrain selected tool
capabilities. Content filters and model refusals are not a complete security
boundary. See [OpenShell limitations](docs/openshell.md) and
[content-safety limitations](docs/gameplay-skills.md#reply-filtering).

Robot motion requires an attended setup, matching SDK/daemon versions, and
physical verification. The agent-missions demo uses simulated motion; its tests
do not certify the real robot's physical limits.
