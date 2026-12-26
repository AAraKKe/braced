In very rare cases, an import of braced while Python was ending could use memory that had already been released, which could end the
process. JSON data could not cause this, and importing braced at the start of a program, as usual, was not affected.
