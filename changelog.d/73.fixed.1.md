In a program that embeds Python, ends it and starts it again, `dumps` no longer ends the process because of a daemon thread that was
still in a call when Python ended. This concerned Linux with glibc and Python 3.10 to 3.12, and early releases of 3.13.
