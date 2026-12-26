/* Embeds CPython and ends it while a daemon thread is in braced.dumps, in a function written in C. CPython
 * ends such a thread with pthread_exit when it wants the GIL back. This program goes on meanwhile
 * (test_daemon_threads.py). Only for glibc, where pthread_exit unwinds the stack; compile with -fexceptions.
 *
 *   daemon MODE
 *
 * "alone": the program lives on without Python.
 * "again": it starts Python again before the unwinding gets to braced. CPython then says no more that it ends.
 * "other": as "again"; then a thread of the new interpreter ends itself, which is a bug. */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static sem_t inside, ended, unwinding, go;

static void wait_for(sem_t *s)
{
    while (sem_wait(s) != 0) {
    }
}

static void unwound(int *unused)
{
    sem_post(&unwinding);
    wait_for(&go);
}

static PyObject *stay(PyObject *self, PyObject *arg)
{
    int here __attribute__((cleanup(unwound))) = 0;
    sem_post(&inside);
    Py_BEGIN_ALLOW_THREADS
    wait_for(&ended);
    Py_END_ALLOW_THREADS
    puts("the thread went on");
    return NULL;
}

static PyObject *leave(PyObject *self, PyObject *arg)
{
    pthread_exit(NULL);
}

static PyMethodDef functions[] = {{"stay", stay, METH_O, NULL}, {"leave", leave, METH_O, NULL}};

static void start(PyMethodDef *function)
{
    Py_Initialize();
    PyObject *f = PyCFunction_New(function, NULL);
    if (f == NULL || PyDict_SetItemString(PyEval_GetBuiltins(), "f", f) < 0 ||
        PyRun_SimpleString("import braced, threading\n"
                           "def use():\n"
                           "    assert braced.loads(braced.dumps([1, {'a': [2.5, 'b']}])) == [1, {'a': [2.5, 'b']}]\n"
                           "def call(): braced.dumps(['x' * 40000, {'a': object()}], default=f)\n"
                           "use()\n") != 0) {
        _exit(3);
    }
    Py_DECREF(f);
}

int main(int argc, char **argv)
{
    const char *mode = argc > 1 ? argv[1] : "";
    setvbuf(stdout, NULL, _IONBF, 0);
    sem_init(&inside, 0, 0);
    sem_init(&ended, 0, 0);
    sem_init(&unwinding, 0, 0);
    sem_init(&go, 0, 0);

    start(&functions[0]);
    if (PyRun_SimpleString("threading.Thread(target=call, daemon=True).start()\n") != 0) {
        return 3;
    }
    Py_BEGIN_ALLOW_THREADS
    wait_for(&inside);
    Py_END_ALLOW_THREADS
    if (Py_FinalizeEx() != 0) {
        return 3;
    }
    sem_post(&ended);
    struct timespec limit;
    clock_gettime(CLOCK_REALTIME, &limit);
    limit.tv_sec += 10;
    if (sem_timedwait(&unwinding, &limit) != 0) {
        puts("the thread waits"); /* later releases of 3.13 */
        return 0;
    }
    if (strcmp(mode, "alone") == 0) {
        sem_post(&go);
        sleep(2); /* braced ends the process after one second if it takes this for a bug */
        puts("alone");
        return 0;
    }
    start(&functions[1]);
    sem_post(&go);
    Py_BEGIN_ALLOW_THREADS
    sleep(2);
    Py_END_ALLOW_THREADS
    if (PyRun_SimpleString("use()\n") != 0) {
        return 3;
    }
    puts("again");
    if (strcmp(mode, "other") == 0) {
        PyRun_SimpleString("t = threading.Thread(target=call); t.start(); t.join(60)\n");
        puts("the other thread did not end the process");
    }
    return Py_FinalizeEx() != 0;
}
