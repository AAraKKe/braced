Experimental support for free-threaded Python 3.14.1 and later, and 3.15. There are no wheels for it yet, so `pip` builds braced from source.
Importing braced leaves the GIL off. NumPy arrays are not written there, but passed to `default`.
