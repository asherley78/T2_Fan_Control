# Reporting a security fault

Please report it privately, with
[Report a vulnerability](https://github.com/asherley78/T2_Fan_Control/security/advisories/new),
not in a public issue. Only the newest release is supported.

`t2fan` runs as root and builds and loads a kernel driver, so anything that
lets another account change what is built, loaded or written matters.
