"""Privacy Policy Firewall for Kubernetes.

A validating admission webhook that builds a data-flow graph from PVC annotations and
declared service dependencies, then rejects changes that would let sensitive data reach a
public Service declared for a different purpose.
"""

__version__ = "0.1.0"
