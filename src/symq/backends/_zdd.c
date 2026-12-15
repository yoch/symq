/* Native core of the monomial ZDD (CPython extension, C API only).
 *
 * Same structure and recursions as ``symq.backends.zdd``: node 0 is the empty family, node 1
 * is {empty set}, nodes are hash-consed on (level, lo, hi), and the Boolean-ring product uses
 * PQ = P0Q0 + v(P0Q1 + P1Q0 + P1Q1). Exact: no garbage collection, no reordering, no
 * approximation. Budgets raise ``symq.resources.ResourceLimitExceeded`` like the Python guard.
 *
 * Invariants relied upon below:
 *   - children always have smaller ids than their parent, so any bottom-up quantity (term
 *     count, minimum monomial) can be computed in id order without recursion;
 *   - node ids are plain Python ints, so values stay comparable with the rest of the package;
 *   - no raw node pointer survives a call that can grow the table (reallocation).
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>

/* The module uses single-phase initialization and guards a manager against concurrent use with a
 * plain ``int`` that is only safe under the GIL. Refuse to build for a free-threaded interpreter
 * rather than ship a core whose guard can be raced; ``tools/build_native.py`` reports this before
 * the compiler does, and the package then installs with its pure-Python backends. */
#ifdef Py_GIL_DISABLED
#error "the symq native ZDD core does not support free-threaded CPython (Py_GIL_DISABLED)"
#endif

#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#if defined(_WIN32)
#include <windows.h>
#else
#include <time.h>
#endif

#ifdef SYMQ_FAULT_INJECT
/* Test instrumentation, compiled only by ``tools/sanitize_native.py`` (never by the package
 * build): make one chosen allocation of this file fail, so that every out-of-memory path can be
 * exercised deterministically under AddressSanitizer. Allocations are numbered from the last
 * ``_fault_inject`` call; in sticky mode every allocation from the chosen one on fails, as under
 * real memory exhaustion. Each call site is also counted by source line, so a test can tell
 * which sites were reached and which were made to fail. Only ``malloc``/``calloc``/``realloc``
 * of this file are covered, not the allocations CPython makes for the objects this module
 * creates. The counters are atomic because ``simulate`` allocates with the GIL released.
 * This block comes after every other #include of the file: the macros at its end must not
 * rewrite a declaration inside a system header. */
#include <stdatomic.h>

#define SYMQ_FAULT_LINES 8192 /* above the line count of this file */

static atomic_long symq_fault_calls = 0;
static atomic_long symq_fault_at = -1; /* index of the allocation to fail; negative: none */
static atomic_int symq_fault_sticky = 0;
static atomic_long symq_site_calls[SYMQ_FAULT_LINES];
static atomic_long symq_site_failures[SYMQ_FAULT_LINES];

static int symq_fault(int line)
{
    long index = atomic_fetch_add(&symq_fault_calls, 1);
    long at = atomic_load(&symq_fault_at);
    int fail = at >= 0 && (index == at || (index > at && atomic_load(&symq_fault_sticky)));

    if (line >= 0 && line < SYMQ_FAULT_LINES) {
        atomic_fetch_add(&symq_site_calls[line], 1);
        if (fail) {
            atomic_fetch_add(&symq_site_failures[line], 1);
        }
    }
    return fail;
}

static void *symq_malloc(size_t size, int line)
{
    return symq_fault(line) ? NULL : malloc(size);
}

static void *symq_calloc(size_t count, size_t size, int line)
{
    return symq_fault(line) ? NULL : calloc(count, size);
}

static void *symq_realloc(void *pointer, size_t size, int line)
{
    return symq_fault(line) ? NULL : realloc(pointer, size);
}

/* From here on, every allocation site of this file goes through the wrappers above. */
#define malloc(size) symq_malloc((size), __LINE__)
#define calloc(count, size) symq_calloc((count), (size), __LINE__)
#define realloc(pointer, size) symq_realloc((pointer), (size), __LINE__)
#endif

#define NODE_NONE UINT32_MAX
#define MAX_WIDTH 128
/* Largest accepted ``cache_limit``: 2^28 entries of 16 bytes = 4 GiB. */
#define MAX_CACHE_LIMIT ((long long)1 << 28)
/* A family over 64 variables can hold 2^64 monomials, which no int64_t can count: counts
 * saturate here, and a saturated count means "at least TERMS_SATURATED". */
#define TERMS_SATURATED INT64_MAX
/* Node ids are uint32_t; NODE_NONE and the "id + 1" encoding of hash slots reserve the top values,
 * and power-of-two tables cannot double past 2^31 entries. */
#define NODE_ID_LIMIT (UINT32_MAX - 2u)
#define TABLE_CAPACITY_LIMIT (UINT32_C(1) << 31)

typedef struct {
    uint32_t lo;
    uint32_t hi;
    uint32_t level;
} Node;

typedef struct {
    uint32_t a;
    uint32_t b;
    uint32_t value;
    uint32_t op; /* 0 = xor, 1 = product */
} CacheEntry;

typedef struct {
    PyObject_HEAD

    Node *nodes;
    uint32_t count;
    uint32_t capacity;
    uint32_t *hash; /* open addressing; slot holds node id + 1, 0 is empty */
    uint32_t hash_capacity;
    uint32_t hash_used;
    CacheEntry *cache;
    uint32_t cache_capacity;
    uint32_t cache_wanted; /* lossy mode: the configured capacity, allocated on first use */
    uint32_t cache_used;
    int cache_lossy; /* 0: lossless growing table (default); 1: fixed direct-mapped, overwrites */
    int64_t *terms;   /* monomial count per node, maintained on insert */
    uint32_t *min_degrees; /* minimum monomial degree per node; filled on demand */
    uint64_t *min_masks;   /* minimum monomial mask per node; filled on demand */
    uint64_t *min_masks_high; /* allocated only for managers wider than 64 variables */
    uint32_t min_filled;   /* nodes below this id have their entries computed */
    uint32_t min_capacity;
    uint32_t width;
    int32_t *level_of;
    uint32_t *order;
    uint64_t var_of_level[MAX_WIDTH]; /* variable bit mask of each level; unused levels: 0 */
    uint64_t var_high_of_level[MAX_WIDTH];

    double started;
    double deadline; /* absolute perf_counter deadline; 0.0: none */
    double budget_seconds;
    int64_t max_nodes;
    int64_t max_terms;
    int64_t max_bytes; /* bound on the manager's native arrays; 0: none */
    uint64_t ticks;

    /* Error tracking for safe GIL-free execution. Counts stay 64-bit integers end to end:
     * routing them through ``double`` would make INT64_MAX round to 2**63 and the cast back
     * undefined. ``error_seconds`` is the only floating-point path. */
    const char *error_resource;
    int64_t error_limit;
    int64_t error_observed;
    double error_seconds_limit;
    double error_seconds_observed;
    int error_saturated; /* the observed term count is a lower bound at TERMS_SATURATED */
    int error_nomem;
    /* Set (with the GIL held) while ``simulate`` runs without the GIL. Every method checks it
     * first, since the node tables are reallocated during a simulation. */
    int busy;
} Manager;

static PyTypeObject NativeZDDManagerType;

/* ------------------------------------------------------------------ time & guard */

#if defined(_WIN32)
static inline double get_c_time(void)
{
    LARGE_INTEGER freq, counter;
    QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&counter);
    return (double)counter.QuadPart / (double)freq.QuadPart;
}
#else
static inline double get_c_time(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}
#endif

/* ``limit`` and ``observed`` are passed as exact integers on the count path: converting
 * INT64_MAX to ``double`` rounds it to 2**63, whose cast back is undefined. */
static int raise_limit_counts(const char *resource, int64_t limit, int64_t observed,
                              int saturated)
{
    PyObject *module = PyImport_ImportModule("symq.resources");
    PyObject *cls, *args, *exc;

    if (module == NULL) {
        return -1;
    }
    cls = PyObject_GetAttrString(module, "ResourceLimitExceeded");
    Py_DECREF(module);
    if (cls == NULL) {
        return -1;
    }
    if (saturated) {
        args = Py_BuildValue("(sLLs)", resource, (long long)limit, (long long)observed,
                             "lower bound: the count saturates at 2**63 - 1");
    } else {
        args = Py_BuildValue("(sLL)", resource, (long long)limit, (long long)observed);
    }
    if (args == NULL) {
        Py_DECREF(cls);
        return -1;
    }
    exc = PyObject_CallObject(cls, args);
    Py_DECREF(args);
    Py_DECREF(cls);
    if (exc == NULL) {
        return -1;
    }
    PyErr_SetObject((PyObject *)Py_TYPE(exc), exc);
    Py_DECREF(exc);
    return -1;
}

static int raise_limit(const char *resource, double limit, double observed, int saturated)
{
    (void)saturated; /* a time limit is never a saturated count */
    /* Imports nothing but symq.resources, so no node id is live across it. */
    PyObject *module = PyImport_ImportModule("symq.resources");
    PyObject *cls, *args, *exc;

    if (module == NULL) {
        return -1;
    }
    cls = PyObject_GetAttrString(module, "ResourceLimitExceeded");
    Py_DECREF(module);
    if (cls == NULL) {
        return -1;
    }
    if (strcmp(resource, "seconds") == 0) {
        args = Py_BuildValue("(sdd)", resource, limit, observed);
    } else {
        PyErr_SetString(PyExc_RuntimeError, "internal error: count limit reported as double");
        Py_DECREF(cls);
        return -1;
    }
    if (args == NULL) {
        Py_DECREF(cls);
        return -1;
    }
    exc = PyObject_CallObject(cls, args);
    Py_DECREF(args);
    Py_DECREF(cls);
    if (exc == NULL) {
        return -1;
    }
    PyErr_SetObject((PyObject *)Py_TYPE(exc), exc);
    Py_DECREF(exc);
    return -1;
}

static inline int record_limit_seconds(Manager *m, double limit, double observed)
{
    m->error_resource = "seconds";
    m->error_seconds_limit = limit;
    m->error_seconds_observed = observed;
    return -1;
}

static inline int record_limit_count(Manager *m, const char *resource, int64_t limit,
                                     int64_t observed, int saturated)
{
    m->error_resource = resource;
    m->error_limit = limit;
    m->error_observed = observed;
    m->error_saturated = saturated;
    return -1;
}

static inline int handle_manager_error(Manager *m)
{
    if (m->error_nomem) {
        m->error_nomem = 0;
        PyErr_NoMemory();
        return -1;
    }
    if (m->error_resource != NULL) {
        const char *resource = m->error_resource;

        m->error_resource = NULL;
        if (strcmp(resource, "seconds") == 0) {
            raise_limit(resource, m->error_seconds_limit, m->error_seconds_observed, 0);
        } else {
            raise_limit_counts(resource, m->error_limit, m->error_observed, m->error_saturated);
        }
        return -1;
    }
    if (!PyErr_Occurred()) {
        PyErr_SetString(PyExc_RuntimeError, "native zdd operation failed");
    }
    return -1;
}

static int check_idle(Manager *m)
{
    if (m->busy) {
        PyErr_SetString(PyExc_RuntimeError,
                        "manager cannot be used while another thread is simulating on it");
        return -1;
    }
    return 0;
}

static int check_time(Manager *m)
{
    double now;

    if (m->deadline == 0.0) {
        return 0;
    }
    now = get_c_time();
    if (now > m->deadline) {
        return record_limit_seconds(m, m->budget_seconds, now - m->started);
    }
    return 0;
}

/* Deadline check at a public boundary, where the GIL is held and an exception can be raised
 * immediately (``check_time`` only records, for the GIL-free gate loop). */
static int check_time_now(Manager *m)
{
    if (m->deadline == 0.0) {
        return 0;
    }
    {
        double now = get_c_time();

        if (now > m->deadline) {
            return raise_limit("seconds", m->budget_seconds, now - m->started, 0);
        }
    }
    return 0;
}

static inline int tick(Manager *m)
{
    if (((++m->ticks) & 0x3FF) == 0) {
        return check_time(m);
    }
    return 0;
}

/* ----------------------------------------------------------- memory budget */

/* Bytes of the manager's native arrays for the given capacities (the quantity reported by
 * ``memory_info()["manager_bytes"]``). Temporary buffers of one call are not included. */
static uint64_t manager_bytes_for(const Manager *m, uint64_t node_capacity, uint64_t hash_capacity,
                                  uint64_t cache_capacity, uint64_t min_capacity)
{
    return (uint64_t)sizeof(Manager)
        + node_capacity * (sizeof(Node) + sizeof(int64_t))
        + hash_capacity * sizeof(uint32_t)
        + cache_capacity * sizeof(CacheEntry)
        + min_capacity * (sizeof(uint32_t) + sizeof(uint64_t) * (m->width > 64 ? 2 : 1))
        + (uint64_t)m->width * (sizeof(int32_t) + sizeof(uint32_t));
}

static inline uint64_t manager_bytes(const Manager *m)
{
    return manager_bytes_for(m, m->capacity, m->hash_capacity, m->cache_capacity,
                             m->min_capacity);
}

/* Refuse a growth that would take the native arrays above ``max_bytes``. Records the error, so
 * it is safe without the GIL; the caller reports it through ``handle_manager_error``. */
static inline int check_bytes(Manager *m, uint64_t projected)
{
    if (m->max_bytes > 0 && projected > (uint64_t)m->max_bytes) {
        return record_limit_count(m, "bytes", m->max_bytes,
                                  projected > (uint64_t)INT64_MAX ? INT64_MAX : (int64_t)projected,
                                  0);
    }
    return 0;
}

/* ``max_terms`` bounds the monomial count of every wire value and product, as the explicit
 * backends do; a saturated count is reported as a lower bound. Safe without the GIL. */
static inline int check_terms(Manager *m, uint32_t node)
{
    if (m->max_terms > 0 && m->terms[node] > m->max_terms) {
        return record_limit_count(m, "terms", m->max_terms, m->terms[node],
                                  m->terms[node] == TERMS_SATURATED);
    }
    return 0;
}

/* ----------------------------------------------------------- unique table */

static inline uint32_t hash_key(uint32_t level, uint32_t lo, uint32_t hi)
{
    uint64_t h = ((uint64_t)level << 43) ^ ((uint64_t)lo << 22) ^ (uint64_t)hi;
    h ^= h >> 31;
    h *= UINT64_C(0x9E3779B97F4A7C15);
    h ^= h >> 29;
    return (uint32_t)h;
}

static int hash_rebuild(Manager *m, uint32_t capacity)
{
    uint32_t *table = calloc(capacity, sizeof(uint32_t));

    if (table == NULL) {
        m->error_nomem = 1;
        return -1;
    }
    for (uint32_t id = 2; id < m->count; id++) {
        const Node *node = &m->nodes[id];
        uint32_t mask = capacity - 1;
        uint32_t slot = hash_key(node->level, node->lo, node->hi) & mask;

        while (table[slot] != 0) {
            slot = (slot + 1) & mask;
        }
        table[slot] = id + 1;
    }
    free(m->hash);
    m->hash = table;
    m->hash_capacity = capacity;
    m->hash_used = m->count - 2;
    return 0;
}

static int grow_nodes(Manager *m)
{
    uint64_t wanted = (uint64_t)m->capacity * 2;
    uint32_t capacity;
    Node *nodes;
    int64_t *terms;

    if (wanted > (uint64_t)NODE_ID_LIMIT + 1) {
        wanted = (uint64_t)NODE_ID_LIMIT + 1;
    }
    if (wanted <= m->capacity) {
        return record_limit_count(m, "nodes", (int64_t)NODE_ID_LIMIT - 2, (int64_t)m->count, 0);
    }
    if (check_bytes(m, manager_bytes_for(m, wanted, m->hash_capacity, m->cache_capacity,
                                         m->min_capacity)) < 0) {
        return -1;
    }
    capacity = (uint32_t)wanted;
    nodes = realloc(m->nodes, (size_t)capacity * sizeof(Node));

    if (nodes == NULL) {
        m->error_nomem = 1;
        return -1;
    }
    m->nodes = nodes;
    terms = realloc(m->terms, (size_t)capacity * sizeof(int64_t));
    if (terms == NULL) {
        m->error_nomem = 1;
        return -1;
    }
    m->terms = terms;
    m->capacity = capacity;
    return 0;
}

static int mk(Manager *m, uint32_t level, uint32_t lo, uint32_t hi, uint32_t *out)
{
    const Node *node;
    uint32_t mask, slot;

    if (hi == 0) {
        *out = lo;
        return 0;
    }
    mask = m->hash_capacity - 1;
    slot = hash_key(level, lo, hi) & mask;
    for (;;) {
        uint32_t stored = m->hash[slot];

        if (stored == 0) {
            break;
        }
        node = &m->nodes[stored - 1];
        if (node->level == level && node->lo == lo && node->hi == hi) {
            *out = stored - 1;
            return 0;
        }
        slot = (slot + 1) & mask;
    }
    /* ``max_nodes`` bounds internal nodes, the same quantity as the Python backend's
     * ``node_count``: the two terminals are not counted. */
    if (m->max_nodes > 0 && (int64_t)(m->count - 1) > m->max_nodes) {
        return record_limit_count(m, "nodes", m->max_nodes, (int64_t)(m->count - 1), 0);
    }
    if (m->count >= NODE_ID_LIMIT) {
        return record_limit_count(m, "nodes", (int64_t)NODE_ID_LIMIT - 2, (int64_t)m->count, 0);
    }
    if (m->count == m->capacity && grow_nodes(m) < 0) {
        return -1;
    }
    if ((uint64_t)(m->hash_used + 1) * 4 >= (uint64_t)m->hash_capacity * 3) {
        if (m->hash_capacity >= TABLE_CAPACITY_LIMIT) {
            return record_limit_count(m, "nodes", (int64_t)NODE_ID_LIMIT - 2,
                                      (int64_t)m->count, 0);
        }
        if (check_bytes(m, manager_bytes_for(m, m->capacity, (uint64_t)m->hash_capacity * 2,
                                             m->cache_capacity, m->min_capacity)) < 0
            || hash_rebuild(m, m->hash_capacity * 2) < 0) {
            return -1;
        }
        mask = m->hash_capacity - 1;
        slot = hash_key(level, lo, hi) & mask;
        while (m->hash[slot] != 0) {
            slot = (slot + 1) & mask;
        }
    }
    m->nodes[m->count].level = level;
    m->nodes[m->count].lo = lo;
    m->nodes[m->count].hi = hi;
    m->terms[m->count] = m->terms[lo] > TERMS_SATURATED - m->terms[hi]
                             ? TERMS_SATURATED
                             : m->terms[lo] + m->terms[hi];
    m->hash[slot] = m->count + 1;
    m->hash_used++;
    *out = m->count;
    m->count++;
    return 0;
}

/* ------------------------------------------------------------ op cache */

static inline uint32_t cache_hash(uint32_t op, uint32_t a, uint32_t b)
{
    uint64_t h = ((uint64_t)b << 33) ^ ((uint64_t)a << 2) ^ (uint64_t)op;
    h ^= h >> 30;
    h *= UINT64_C(0xBF58476D1CE4E5B9);
    h ^= h >> 27;
    return (uint32_t)h;
}

static CacheEntry *cache_slot(CacheEntry *table, uint32_t capacity, uint32_t op, uint32_t a,
                              uint32_t b)
{
    uint32_t mask = capacity - 1;
    uint32_t slot = cache_hash(op, a, b) & mask;

    while (table[slot].value != NODE_NONE) {
        if (table[slot].a == a && table[slot].b == b && table[slot].op == op) {
            break;
        }
        slot = (slot + 1) & mask;
    }
    return &table[slot];
}

static int cache_grow(Manager *m)
{
    uint32_t capacity;
    CacheEntry *table;

    /* Only the lossless path calls this. Lossy growth (see cache_put) copies its entries
     * direct-mapped, without probing; doubling a power of two maps no two entries to one slot,
     * so the copy loses none (later stores still overwrite, as in any direct-mapped table). */
    if (m->cache_capacity >= TABLE_CAPACITY_LIMIT) {
        return record_limit_count(m, "cache entries", (int64_t)TABLE_CAPACITY_LIMIT,
                                  (int64_t)m->cache_used + 1, 0);
    }
    capacity = m->cache_capacity * 2;
    if (check_bytes(m, manager_bytes_for(m, m->capacity, m->hash_capacity, capacity,
                                         m->min_capacity)) < 0) {
        return -1;
    }
    table = malloc((size_t)capacity * sizeof(CacheEntry));

    if (table == NULL) {
        m->error_nomem = 1;
        return -1;
    }
    /* ``NODE_NONE`` is all-ones, so one ``memset`` clears the whole table. The previous loop
     * wrote 16 bytes per slot one at a time, i.e. one pass over 256 MiB at the largest
     * capacity -- more expensive than the rehash that follows it. */
    memset(table, 0xFF, (size_t)capacity * sizeof(CacheEntry));
    for (uint32_t i = 0; i < m->cache_capacity; i++) {
        CacheEntry *old = &m->cache[i];

        if (old->value != NODE_NONE) {
            *cache_slot(table, capacity, old->op, old->a, old->b) = *old;
        }
    }
    free(m->cache);
    m->cache = table;
    m->cache_capacity = capacity;
    return 0;
}

/* Lossy mode (``cache_limit`` > 0): a fixed, power-of-two array indexed by the hash, where a
 * store overwrites whatever lives in its slot. Results do not depend on the cache (a dropped
 * entry is recomputed to the same hash-consed node), only the work does. Empty slots are
 * filled with 0xFF bytes: ``op`` is only ever 0 or 1 and ``a`` never NODE_NONE, so an empty
 * slot cannot match any key. */
/* Lossy mode allocates its table on first use; returns 0 on success. */
static int cache_ensure(Manager *m)
{
    uint32_t initial;

    if (m->cache != NULL) {
        return 0;
    }
    initial = m->cache_wanted < 2048 ? m->cache_wanted : 2048;
    if (check_bytes(m, manager_bytes_for(m, m->capacity, m->hash_capacity, initial,
                                         m->min_capacity)) < 0) {
        return -1;
    }
    m->cache = malloc((size_t)initial * sizeof(CacheEntry));
    if (m->cache == NULL) {
        m->error_nomem = 1;
        return -1;
    }
    memset(m->cache, 0xFF, (size_t)initial * sizeof(CacheEntry));
    m->cache_capacity = initial;
    return 0;
}

static inline int cache_get(Manager *m, uint32_t op, uint32_t a, uint32_t b, uint32_t *out)
{
    if (m->cache_lossy) {
        const CacheEntry *slot;

        if (m->cache == NULL) {
            return 0;
        }
        slot = &m->cache[cache_hash(op, a, b) & (m->cache_capacity - 1)];

        if (slot->a == a && slot->b == b && slot->op == op) {
            *out = slot->value;
            return 1;
        }
        return 0;
    } else {
        CacheEntry *entry = cache_slot(m->cache, m->cache_capacity, op, a, b);

        if (entry->value == NODE_NONE) {
            return 0;
        }
        *out = entry->value;
        return 1;
    }
}

static inline int cache_put(Manager *m, uint32_t op, uint32_t a, uint32_t b, uint32_t value)
{
    CacheEntry *entry;

    if (m->cache_lossy) {
        /* The limit is a *ceiling*, not a reservation: the table starts at 2 048 entries and
         * doubles until it reaches ``cache_wanted``, after which it is
         * fixed and a store overwrites its slot. A short run therefore never allocates or
         * touches memory sized for a long one, and a long run still stays under the bound. */
        if (cache_ensure(m) < 0) {
            return -1;
        }
        entry = &m->cache[cache_hash(op, a, b) & (m->cache_capacity - 1)];
        /* Growth is demand-driven up to ``cache_wanted``: when three quarters of the slots are
         * used, every entry is copied into the table twice as large in one direct-mapped pass,
         * without probing. Both capacities are powers of two, so old slot ``s`` maps to ``s`` or
         * ``s`` + old capacity and no two entries meet: all survive the growth instead of being
         * dropped with the old table. Results never depend on it either way: a
         * dropped entry is recomputed to the same hash-consed node. Since ``cache_used`` is no
         * longer reset, the table reaches ``cache_wanted`` sooner than when growth emptied it.
         * Like the ``memset`` of the new table, the copy is O(old capacity) and reads no clock:
         * with a very large ``cache_limit`` one growth can run past the deadline by its own
         * duration before the next ``tick`` sees it. */
        if (entry->value == NODE_NONE) {
            m->cache_used++;
        }
        entry->a = a;
        entry->b = b;
        entry->op = op;
        entry->value = value;
        if (m->cache_capacity < m->cache_wanted
            && (uint64_t)(m->cache_used + 1) * 4 >= (uint64_t)m->cache_capacity * 3) {
            uint32_t capacity = m->cache_capacity * 2;

            if (capacity > m->cache_wanted) {
                capacity = m->cache_wanted;
            }
            if (check_bytes(m, manager_bytes_for(m, m->capacity, m->hash_capacity, capacity,
                                                 m->min_capacity)) < 0) {
                return -1;
            }
            {
                CacheEntry *table = malloc((size_t)capacity * sizeof(CacheEntry));

                if (table == NULL) {
                    m->error_nomem = 1;
                    return -1;
                }
                memset(table, 0xFF, (size_t)capacity * sizeof(CacheEntry));
                {
                    uint32_t new_mask = capacity - 1;
                    uint32_t kept = 0;

                    for (uint32_t i = 0; i < m->cache_capacity; i++) {
                        const CacheEntry *old = &m->cache[i];

                        if (old->value != NODE_NONE) {
                            CacheEntry *dst =
                                &table[cache_hash(old->op, old->a, old->b) & new_mask];

                            if (dst->value == NODE_NONE) {
                                kept++;
                            }
                            *dst = *old;
                        }
                    }
                    m->cache_used = kept;
                }
                free(m->cache);
                m->cache = table;
                m->cache_capacity = capacity;
            }
        }
        return 0;
    }
    if ((uint64_t)(m->cache_used + 1) * 4 >= (uint64_t)m->cache_capacity * 3) {
        if (cache_grow(m) < 0) {
            return -1;
        }
    }
    entry = cache_slot(m->cache, m->cache_capacity, op, a, b);
    if (entry->value == NODE_NONE) {
        entry->a = a;
        entry->b = b;
        entry->op = op;
        entry->value = value;
        m->cache_used++;
    }
    return 0;
}

/* ------------------------------------------------------------- recursions */

/* Depth is bounded by the number of levels: every call strictly descends in the level of at
 * least one operand, and both operands are below the result level. */
static int xor_rec(Manager *m, uint32_t left, uint32_t right, uint32_t *out)
{
    uint32_t ll, lh, rl, rh, level, lo, hi;

    if (left == 0) {
        *out = right;
        return 0;
    }
    if (right == 0) {
        *out = left;
        return 0;
    }
    if (left == right) {
        *out = 0;
        return 0;
    }
    if (left > right) {
        uint32_t swap = left;
        left = right;
        right = swap;
    }
    if (cache_get(m, 0, left, right, out)) {
        return 0;
    }
    if (tick(m) < 0) {
        return -1;
    }
    ll = m->nodes[left].level;
    rl = m->nodes[right].level;
    if (ll == rl) {
        lh = m->nodes[left].hi;
        rh = m->nodes[right].hi;
        level = ll;
        if (xor_rec(m, m->nodes[left].lo, m->nodes[right].lo, &lo) < 0
            || xor_rec(m, lh, rh, &hi) < 0) {
            return -1;
        }
    } else if (ll < rl) {
        level = ll;
        if (xor_rec(m, m->nodes[left].lo, right, &lo) < 0) {
            return -1;
        }
        hi = m->nodes[left].hi;
    } else {
        level = rl;
        if (xor_rec(m, left, m->nodes[right].lo, &lo) < 0) {
            return -1;
        }
        hi = m->nodes[right].hi;
    }
    if (mk(m, level, lo, hi, out) < 0) {
        return -1;
    }
    return cache_put(m, 0, left, right, *out);
}

static int product_rec(Manager *m, uint32_t left, uint32_t right, uint32_t *out)
{
    uint32_t ll, rl, level, l0, l1, r0, r1, low, high, t1, t2, t3;

    if (left == 0 || right == 0) {
        *out = 0;
        return 0;
    }
    if (left == 1) {
        *out = right;
        return 0;
    }
    if (right == 1 || left == right) {
        *out = left;
        return 0;
    }
    if (left > right) {
        uint32_t swap = left;
        left = right;
        right = swap;
    }
    if (cache_get(m, 1, left, right, out)) {
        return 0;
    }
    if (tick(m) < 0) {
        return -1;
    }
    ll = m->nodes[left].level;
    rl = m->nodes[right].level;
    /* PQ = P0Q0 + v(P0Q1 + P1Q0 + P1Q1), as in ``ZDDAlgebra.multiply``. On unequal levels the
     * operand that does not test ``v`` has cofactors (itself, 0), so two of the three high
     * products have a 0 operand, and both XORs a 0 operand. Those four calls return from the zero
     * tests at their entry, before ``cache_get``, ``tick`` and ``mk``, and cannot fail; the other
     * two products run in the same order (low first). Skipping the trivial calls, as ``xor_rec``
     * does, therefore leaves results, node ids, the unique table, the cache, ``ticks`` and every
     * allocation unchanged (tests/test_native_product_branches.py). */
    if (ll == rl) {
        level = ll;
        l0 = m->nodes[left].lo;
        l1 = m->nodes[left].hi;
        r0 = m->nodes[right].lo;
        r1 = m->nodes[right].hi;
        if (product_rec(m, l0, r0, &low) < 0 || product_rec(m, l0, r1, &t1) < 0
            || product_rec(m, l1, r0, &t2) < 0 || product_rec(m, l1, r1, &t3) < 0) {
            return -1;
        }
        if (xor_rec(m, t1, t2, &t1) < 0 || xor_rec(m, t1, t3, &high) < 0) {
            return -1;
        }
    } else if (ll < rl) {
        /* Q = right does not test v: Q0 = right, Q1 = 0, so PQ = P0Q + v(P1Q). */
        level = ll;
        l0 = m->nodes[left].lo;
        l1 = m->nodes[left].hi;
        if (product_rec(m, l0, right, &low) < 0 || product_rec(m, l1, right, &high) < 0) {
            return -1;
        }
    } else {
        /* P = left does not test v: P0 = left, P1 = 0, so PQ = PQ0 + v(PQ1). */
        level = rl;
        r0 = m->nodes[right].lo;
        r1 = m->nodes[right].hi;
        if (product_rec(m, left, r0, &low) < 0 || product_rec(m, left, r1, &high) < 0) {
            return -1;
        }
    }
    if (mk(m, level, low, high, out) < 0) {
        return -1;
    }
    return cache_put(m, 1, left, right, *out);
}

/* --------------------------------------------------------- construction */

/* ``terms`` holds ``count`` distinct masks and is reordered in place: each level partitions it
 * (terms without the level's bit first), so the two cofactors are contiguous slices and no level
 * allocates. The level's bit is left set in the high slice: no deeper level reads it, and a leaf
 * is 1 whatever bits remain. The caller owns the buffer and must not read it afterwards. The
 * result depends only on the set of masks, not on their order. */
static int build_rec(Manager *m, uint64_t *terms, uint32_t count, uint32_t level,
                     uint32_t *out)
{
    uint32_t lo_end = 0, lo, hi;
    uint64_t bit;

    if (count == 0) {
        *out = 0;
        return 0;
    }
    if (level >= m->width) {
        *out = 1;
        return 0;
    }
    bit = m->var_of_level[level];
    for (uint32_t i = 0; i < count; i++) {
        if ((terms[i] & bit) == 0) {
            uint64_t tmp = terms[lo_end];
            terms[lo_end] = terms[i];
            terms[i] = tmp;
            lo_end++;
        }
    }
    if (lo_end == count) {
        return build_rec(m, terms, count, level + 1, out);
    }
    if (lo_end == 0) {
        if (build_rec(m, terms, count, level + 1, &hi) < 0) {
            return -1;
        }
        if (hi == 0) {
            *out = 0;
            return 0;
        }
        return mk(m, level, 0, hi, out);
    }
    if (build_rec(m, terms, lo_end, level + 1, &lo) < 0
        || build_rec(m, terms + lo_end, count - lo_end, level + 1, &hi) < 0) {
        return -1;
    }
    return mk(m, level, lo, hi, out);
}

/* ------------------------------------------------------------- methods */

static Manager *manager_alloc(void)
{
    Manager *m = PyObject_New(Manager, &NativeZDDManagerType);

    if (m == NULL) {
        return NULL;
    }
    m->nodes = NULL;
    m->count = 0;
    m->capacity = 0;
    m->hash = NULL;
    m->hash_capacity = 0;
    m->hash_used = 0;
    m->cache = NULL;
    m->cache_capacity = 0;
    m->cache_wanted = 0;
    m->cache_used = 0;
    m->cache_lossy = 0;
    m->terms = NULL;
    m->min_degrees = NULL;
    m->min_masks = NULL;
    m->min_masks_high = NULL;
    m->min_filled = 0;
    m->min_capacity = 0;
    m->width = 0;
    m->level_of = NULL;
    m->order = NULL;
    memset(m->var_of_level, 0, sizeof(m->var_of_level));
    memset(m->var_high_of_level, 0, sizeof(m->var_high_of_level));
    m->started = 0.0;
    m->deadline = 0.0;
    m->budget_seconds = 0.0;
    m->max_nodes = 0;
    m->max_terms = 0;
    m->max_bytes = 0;
    m->ticks = 0;
    m->error_resource = NULL;
    m->error_limit = 0;
    m->error_observed = 0;
    m->error_seconds_limit = 0.0;
    m->error_seconds_observed = 0.0;
    m->error_saturated = 0;
    m->error_nomem = 0;
    m->busy = 0;
    return m;
}

static void manager_clear(Manager *m)
{
    free(m->nodes);
    free(m->hash);
    free(m->cache);
    free(m->terms);
    free(m->min_degrees);
    free(m->min_masks);
    free(m->min_masks_high);
    free(m->level_of);
    free(m->order);
    m->nodes = NULL;
    m->hash = NULL;
    m->cache = NULL;
    m->terms = NULL;
    m->min_degrees = NULL;
    m->min_masks = NULL;
    m->min_masks_high = NULL;
    m->level_of = NULL;
    m->order = NULL;
}

static void manager_dealloc(PyObject *self)
{
    manager_clear((Manager *)self);
    PyObject_Del(self);
}

static PyObject *manager_new(PyTypeObject *type, PyObject *args, PyObject *kwargs)
{
    static char *keywords[] = {"width",    "order",     "deadline", "started",
                               "max_seconds", "max_nodes", "max_terms", "cache_limit",
                               "max_bytes", NULL};
    int width = 0;
    PyObject *order_obj = Py_None;
    double deadline = 0.0, started = 0.0, max_seconds = 0.0;
    long long max_nodes = 0, max_terms = 0, cache_limit = 0, max_bytes = 0;
    Manager *m;
    unsigned char *seen = NULL;

    (void)type;
    if (!PyArg_ParseTupleAndKeywords(args, kwargs, "i|OdddLLLL:NativeZDDManager", keywords,
                                     &width, &order_obj, &deadline, &started, &max_seconds,
                                     &max_nodes, &max_terms, &cache_limit, &max_bytes)) {
        return NULL;
    }
    if (max_nodes < 0 || max_terms < 0 || max_bytes < 0) {
        PyErr_SetString(PyExc_ValueError, "budget values must be nonnegative");
        return NULL;
    }
    if (width < 1 || width > MAX_WIDTH) {
        PyErr_Format(PyExc_ValueError, "width must be between 1 and %d", MAX_WIDTH);
        return NULL;
    }
    if (cache_limit < 0 || cache_limit > MAX_CACHE_LIMIT) {
        PyErr_Format(PyExc_ValueError, "cache_limit must be between 0 and %lld", MAX_CACHE_LIMIT);
        return NULL;
    }
    m = manager_alloc();
    if (m == NULL) {
        return NULL;
    }
    m->width = (uint32_t)width;
    m->capacity = 32;
    m->hash_capacity = 128;
    m->cache_capacity = 2048;
    if (cache_limit > 0) {
        /* Largest power of two not above the limit, so the limit is a true bound. */
        m->cache_lossy = 1;
        m->cache_capacity = 1;
        while ((long long)m->cache_capacity * 2 <= cache_limit) {
            m->cache_capacity *= 2;
        }
    }
    m->nodes = malloc((size_t)m->capacity * sizeof(Node));
    m->hash = calloc(m->hash_capacity, sizeof(uint32_t));
    /* In lossy mode the table is allocated on the first cache access: a manager that applies a
     * handful of gates never pays for (or touches) a table sized for a long run. In lossless
     * mode the small initial table is allocated here as before. */
    m->cache = m->cache_lossy ? NULL : malloc((size_t)m->cache_capacity * sizeof(CacheEntry));
    m->terms = malloc((size_t)m->capacity * sizeof(int64_t));
    m->level_of = malloc((size_t)width * sizeof(int32_t));
    m->order = malloc((size_t)width * sizeof(uint32_t));
    if (m->nodes == NULL || m->hash == NULL || (!m->cache_lossy && m->cache == NULL)
        || m->terms == NULL || m->level_of == NULL || m->order == NULL) {
        PyErr_NoMemory();
        Py_DECREF(m);
        return NULL;
    }
    m->cache_wanted = m->cache_capacity;
    if (m->cache_lossy) {
        /* Nothing is allocated yet: ``cache_ensure`` creates the initial table on first use
         * and ``cache_put`` doubles it up to ``cache_wanted``. */
        m->cache_capacity = 0;
    } else {
        memset(m->cache, 0xFF, (size_t)m->cache_capacity * sizeof(CacheEntry));
    }
    memset(m->nodes, 0, (size_t)m->capacity * sizeof(Node));
    /* Terminals sit below every level; the Python backend uses ``width`` for them and the
     * recursions rely on that ordering. */
    m->nodes[0].level = (uint32_t)width;
    m->nodes[1].level = (uint32_t)width;
    m->terms[0] = 0;
    m->terms[1] = 1;
    m->count = 2;
    m->hash_used = 0;
    m->max_nodes = max_nodes;
    m->max_terms = max_terms;
    m->max_bytes = max_bytes;
    if (check_bytes(m, manager_bytes(m)) < 0) {
        handle_manager_error(m);
        Py_DECREF(m);
        return NULL;
    }
    if (order_obj == Py_None) {
        for (uint32_t i = 0; i < m->width; i++) {
            m->order[i] = i;
        }
    } else {
        PyObject *fast = PySequence_Fast(order_obj, "order must be a sequence of ints");
        Py_ssize_t n;

        if (fast == NULL) {
            Py_DECREF(m);
            return NULL;
        }
        n = PySequence_Fast_GET_SIZE(fast);
        if (n != (Py_ssize_t)width) {
            Py_DECREF(fast);
            Py_DECREF(m);
            PyErr_SetString(PyExc_ValueError, "order must be a permutation of the variables");
            return NULL;
        }
        seen = calloc((size_t)width, 1);
        if (seen == NULL) {
            Py_DECREF(fast);
            Py_DECREF(m);
            PyErr_NoMemory();
            return NULL;
        }
        for (Py_ssize_t level = 0; level < n; level++) {
            long variable = PyLong_AsLong(PySequence_Fast_GET_ITEM(fast, level));

            if (variable < 0 || variable >= width || seen[variable]) {
                if (!PyErr_Occurred()) {
                    PyErr_SetString(PyExc_ValueError,
                                    "order must be a permutation of the variables");
                }
                free(seen);
                Py_DECREF(fast);
                Py_DECREF(m);
                return NULL;
            }
            seen[variable] = 1;
            m->order[level] = (uint32_t)variable;
        }
        free(seen);
        Py_DECREF(fast);
    }
    for (uint32_t level = 0; level < m->width; level++) {
        m->level_of[m->order[level]] = (int32_t)level;
        if (m->order[level] < 64) {
            m->var_of_level[level] = UINT64_C(1) << m->order[level];
        } else {
            m->var_high_of_level[level] = UINT64_C(1) << (m->order[level] - 64);
        }
    }
    if (deadline > 0.0) {
        /* ``started`` and ``deadline`` are time.perf_counter() values; the simulation loop
         * reads the C clock without the GIL, so shift both onto it once, here. */
        PyObject *module = PyImport_ImportModule("time");
        PyObject *value = NULL;
        double python_now, shift;

        if (module != NULL) {
            value = PyObject_CallMethod(module, "perf_counter", NULL);
            Py_DECREF(module);
        }
        if (value == NULL) {
            Py_DECREF(m);
            return NULL;
        }
        python_now = PyFloat_AsDouble(value);
        Py_DECREF(value);
        if (python_now == -1.0 && PyErr_Occurred()) {
            Py_DECREF(m);
            return NULL;
        }
        shift = get_c_time() - python_now;
        m->started = started + shift;
        m->deadline = deadline + shift;
        m->budget_seconds = max_seconds;
    }
    return (PyObject *)m;
}

/* Exact conversion of a Python integer to a node id. ``PyLong_AsUnsignedLong`` and the
 * "k" format both reduce oversized values modulo the platform width, so the range is checked
 * on the Python object before any narrowing, at any word size. */
static int parse_node_id(PyObject *arg, uint32_t *out)
{
    int overflow = 0;
    long long value = PyLong_AsLongLongAndOverflow(arg, &overflow);

    if (value == -1 && PyErr_Occurred()) {
        return -1;
    }
    if (overflow > 0 || value > (long long)UINT32_MAX) {
        PyErr_SetString(PyExc_ValueError, "node id outside this manager");
        return -1;
    }
    if (overflow < 0 || value < 0) {
        PyErr_SetString(PyExc_ValueError, "node id outside this manager");
        return -1;
    }
    *out = (uint32_t)value;
    return 0;
}

static int parse_node(Manager *m, PyObject *arg, uint32_t *out)
{
    uint32_t value;

    if (parse_node_id(arg, &value) < 0) {
        return -1;
    }
    if (check_idle(m) < 0) {
        return -1;
    }
    if (value >= m->count) {
        PyErr_SetString(PyExc_ValueError, "node id outside this manager");
        return -1;
    }
    *out = value;
    return 0;
}

static PyObject *manager_variable(Manager *m, PyObject *arg)
{
    long index = PyLong_AsLong(arg);
    uint32_t out;

    if (index == -1 && PyErr_Occurred()) {
        return NULL;
    }
    if (check_time_now(m) < 0) {
        return NULL;
    }
    if (check_idle(m) < 0) {
        return NULL;
    }
    if (index < 0 || index >= (long)m->width) {
        PyErr_SetString(PyExc_ValueError, "variable index outside algebra width");
        return NULL;
    }
    if (mk(m, (uint32_t)m->level_of[index], 0, 1, &out) < 0) {
        handle_manager_error(m);
        return NULL;
    }
    return PyLong_FromUnsignedLong(out);
}

static PyObject *manager_xor(Manager *m, PyObject *args)
{
    PyObject *left_obj, *right_obj;
    uint32_t left, right;
    uint32_t out;
    int status;

    if (!PyArg_ParseTuple(args, "OO:xor", &left_obj, &right_obj)) {
        return NULL;
    }
    if (parse_node_id(left_obj, &left) < 0 || parse_node_id(right_obj, &right) < 0) {
        return NULL;
    }
    if (check_idle(m) < 0) {
        return NULL;
    }
    if (left >= m->count || right >= m->count) {
        PyErr_SetString(PyExc_ValueError, "node id outside this manager");
        return NULL;
    }
    status = xor_rec(m, (uint32_t)left, (uint32_t)right, &out);
    if (status == 0) {
        status = check_terms(m, out); /* same max_terms rule as the fused gate loop */
    }
    if (status < 0) {
        handle_manager_error(m);
        return NULL;
    }
    return PyLong_FromUnsignedLong(out);
}

static PyObject *manager_product(Manager *m, PyObject *args)
{
    PyObject *left_obj, *right_obj;
    uint32_t left, right;
    uint32_t out;
    int status;

    if (!PyArg_ParseTuple(args, "OO:product", &left_obj, &right_obj)) {
        return NULL;
    }
    if (parse_node_id(left_obj, &left) < 0 || parse_node_id(right_obj, &right) < 0) {
        return NULL;
    }
    if (check_idle(m) < 0) {
        return NULL;
    }
    if (left >= m->count || right >= m->count) {
        PyErr_SetString(PyExc_ValueError, "node id outside this manager");
        return NULL;
    }
    status = product_rec(m, (uint32_t)left, (uint32_t)right, &out);
    if (status == 0) {
        status = check_terms(m, out); /* same max_terms rule as the fused gate loop */
    }
    if (status < 0) {
        handle_manager_error(m);
        return NULL;
    }
    return PyLong_FromUnsignedLong(out);
}

static PyObject *manager_terms(Manager *m, PyObject *arg)
{
    uint32_t node;

    if (parse_node(m, arg, &node) < 0) {
        return NULL;
    }
    return PyLong_FromLongLong(m->terms[node]);
}

/* The diagram algorithms use levels and IDs, not monomial masks. Only the
 * import/export and witness boundaries need a second word. */
static PyObject *mask_to_python(uint64_t low, uint64_t high)
{
    PyObject *lo = PyLong_FromUnsignedLongLong(low), *hi, *shift, *upper, *result;

    if (lo == NULL || high == 0) {
        return lo;
    }
    hi = PyLong_FromUnsignedLongLong(high);
    shift = PyLong_FromLong(64);
    if (hi == NULL || shift == NULL) {
        Py_XDECREF(hi); Py_XDECREF(shift); Py_DECREF(lo);
        return NULL;
    }
    upper = PyNumber_Lshift(hi, shift);
    Py_DECREF(hi); Py_DECREF(shift);
    if (upper == NULL) {
        Py_DECREF(lo);
        return NULL;
    }
    result = PyNumber_Or(upper, lo);
    Py_DECREF(upper); Py_DECREF(lo);
    return result;
}

static int mask_from_python(PyObject *value, uint32_t width, uint64_t *low, uint64_t *high)
{
    PyObject *shift, *upper;

    if (!PyLong_Check(value)) {
        PyErr_SetString(PyExc_TypeError, "monomial mask must be an integer");
        return -1;
    }
    *low = PyLong_AsUnsignedLongLongMask(value);
    shift = PyLong_FromLong(64);
    if (shift == NULL) return -1;
    upper = PyNumber_Rshift(value, shift);
    Py_DECREF(shift);
    if (upper == NULL) return -1;
    *high = PyLong_AsUnsignedLongLong(upper);
    Py_DECREF(upper);
    if (PyErr_Occurred()) {
        if (PyErr_ExceptionMatches(PyExc_OverflowError))
            PyErr_SetString(PyExc_ValueError, "monomial outside algebra width");
        return -1;
    }
    if (width < 128 && (*high >> (width - 64))) {
        PyErr_SetString(PyExc_ValueError, "monomial outside algebra width");
        return -1;
    }
    return 0;
}

static PyObject *manager_anf(Manager *m, PyObject *arg)
{
    uint32_t node;
    uint32_t capacity, used = 0;
    uint32_t *stack_nodes;
    uint64_t *stack_masks;
    uint64_t *stack_high = NULL;
    PyObject *result;
    uint64_t steps = 0;

    if (check_time_now(m) < 0) {
        return NULL;
    }
    if (parse_node(m, arg, &node) < 0) {
        return NULL;
    }
    if (m->terms[node] == TERMS_SATURATED) {
        /* A saturated count is a lower bound; report it as such rather than letting
         * INT64_MAX round to 2**63 on the way to the exception. */
        if (m->max_terms > 0) {
            if (raise_limit_counts("terms", m->max_terms, TERMS_SATURATED, 1) < 0) {
                return NULL;
            }
        }
        PyErr_SetString(PyExc_OverflowError,
                        "family has at least 2**63 - 1 monomials and cannot be enumerated");
        return NULL;
    }
    if (m->max_terms > 0 && m->terms[node] > m->max_terms) {
        if (raise_limit_counts("terms", m->max_terms, m->terms[node], 0) < 0) {
            return NULL;
        }
    }
    result = PyFrozenSet_New(NULL);
    if (result == NULL) {
        return NULL;
    }
    if (node < 2) {
        if (node == 1) {
            PyObject *item = PyLong_FromLong(0);

            if (item == NULL || PySet_Add(result, item) < 0) {
                Py_XDECREF(item);
                Py_CLEAR(result);
                return NULL;
            }
            Py_DECREF(item);
        }
        return result;
    }
    capacity = 64;
    stack_nodes = malloc((size_t)capacity * sizeof(uint32_t));
    stack_masks = malloc((size_t)capacity * sizeof(uint64_t));
    if (m->width > 64) stack_high = malloc((size_t)capacity * sizeof(uint64_t));
    if (stack_nodes == NULL || stack_masks == NULL || (m->width > 64 && stack_high == NULL)) {
        free(stack_nodes);
        free(stack_masks);
        free(stack_high);
        Py_CLEAR(result);
        PyErr_NoMemory();
        return NULL;
    }
    stack_nodes[0] = node;
    stack_masks[0] = 0;
    if (stack_high != NULL) stack_high[0] = 0;
    used = 1;
    while (used > 0) {
        uint32_t current;
        uint64_t mask;
        uint64_t high;
        PyObject *item;

        if (((++steps) & 0x3FF) == 0 && check_time(m) < 0) {
            free(stack_nodes);
            free(stack_masks);
            free(stack_high);
            Py_CLEAR(result);
            handle_manager_error(m);
            return NULL;
        }
        used--;
        current = stack_nodes[used];
        mask = stack_masks[used];
        high = stack_high == NULL ? 0 : stack_high[used];
        if (current == 0) {
            continue;
        }
        if (current == 1) {
            item = mask_to_python(mask, high);
            if (item == NULL || PySet_Add(result, item) < 0) {
                Py_XDECREF(item);
                free(stack_nodes);
                free(stack_masks);
                free(stack_high);
                Py_CLEAR(result);
                return NULL;
            }
            Py_DECREF(item);
            continue;
        }
        if (used + 2 > capacity) {
            uint32_t bigger = capacity * 2;
            uint32_t *nodes = realloc(stack_nodes, (size_t)bigger * sizeof(uint32_t));
            uint64_t *masks;
            uint64_t *highs = NULL;

            if (nodes != NULL) {
                stack_nodes = nodes;
            }
            masks = realloc(stack_masks, (size_t)bigger * sizeof(uint64_t));
            if (masks != NULL) {
                stack_masks = masks;
            }
            if (stack_high != NULL) {
                highs = realloc(stack_high, (size_t)bigger * sizeof(uint64_t));
                if (highs != NULL) stack_high = highs;
            }
            if (nodes == NULL || masks == NULL || (stack_high != NULL && highs == NULL)) {
                free(stack_nodes);
                free(stack_masks);
                free(stack_high);
                Py_CLEAR(result);
                PyErr_NoMemory();
                return NULL;
            }
            capacity = bigger;
        }
        stack_nodes[used] = m->nodes[current].lo;
        stack_masks[used] = mask;
        if (stack_high != NULL) stack_high[used] = high;
        used++;
        stack_nodes[used] = m->nodes[current].hi;
        stack_masks[used] = mask | m->var_of_level[m->nodes[current].level];
        if (stack_high != NULL)
            stack_high[used] = high | m->var_high_of_level[m->nodes[current].level];
        used++;
    }
    free(stack_nodes);
    free(stack_masks);
    free(stack_high);
    return result;
}

static int compare_uint64(const void *left, const void *right)
{
    uint64_t a = *(const uint64_t *)left;
    uint64_t b = *(const uint64_t *)right;

    return (a > b) - (a < b);
}

static PyObject *manager_from_terms_wide(Manager *m, PyObject *arg)
{
    PyObject *fast = PySequence_Fast(arg, "terms must be a sequence of monomial masks");
    PyObject *seen = NULL;
    uint32_t out = 0;

    if (fast == NULL) return NULL;
    seen = PySet_New(NULL);
    if (seen == NULL) goto failed;
    for (Py_ssize_t i = 0; i < PySequence_Fast_GET_SIZE(fast); i++) {
        PyObject *item = PySequence_Fast_GET_ITEM(fast, i);
        uint64_t low, high;
        uint32_t term = 1;
        int present;

        if (mask_from_python(item, m->width, &low, &high) < 0) goto failed;
        present = PySet_Contains(seen, item);
        if (present < 0) goto failed;
        if (present) continue;
        if (PySet_Add(seen, item) < 0 || check_idle(m) < 0 || check_time_now(m) < 0)
            goto failed;
        for (uint32_t level = m->width; level-- > 0;) {
            if ((low & m->var_of_level[level]) || (high & m->var_high_of_level[level])) {
                if (mk(m, level, 0, term, &term) < 0) {
                    handle_manager_error(m);
                    goto failed;
                }
            }
        }
        if (xor_rec(m, out, term, &out) < 0) {
            handle_manager_error(m);
            goto failed;
        }
    }
    Py_DECREF(seen); Py_DECREF(fast);
    return PyLong_FromUnsignedLong(out);
failed:
    Py_XDECREF(seen); Py_DECREF(fast);
    return NULL;
}

static PyObject *manager_from_terms(Manager *m, PyObject *arg)
{
    if (check_idle(m) < 0 || check_time_now(m) < 0) return NULL;
    if (m->width > 64) return manager_from_terms_wide(m, arg);
    PyObject *fast = PySequence_Fast(arg, "terms must be a sequence of monomial masks");
    Py_ssize_t n;
    uint64_t *terms = NULL;
    uint32_t count = 0, out = 0;

    if (fast == NULL) {
        return NULL;
    }
    n = PySequence_Fast_GET_SIZE(fast);
    if (n > 0) {
        terms = malloc((size_t)n * sizeof(uint64_t));
        if (terms == NULL) {
            Py_DECREF(fast);
            PyErr_NoMemory();
            return NULL;
        }
    }
    for (Py_ssize_t i = 0; i < n; i++) {
        unsigned long long term =
            PyLong_AsUnsignedLongLong(PySequence_Fast_GET_ITEM(fast, i));

        if (term == (unsigned long long)-1 && PyErr_Occurred()) {
            if (PyErr_ExceptionMatches(PyExc_OverflowError)) {
                /* Negative or wider than 64 bits: outside the algebra at every width. */
                PyErr_SetString(PyExc_ValueError, "monomial outside algebra width");
            }
            free(terms);
            Py_DECREF(fast);
            return NULL;
        }
        /* A shift by the full word width is undefined: at width 64 every term fits. */
        if (m->width < 64 && (term >> m->width)) {
            free(terms);
            Py_DECREF(fast);
            PyErr_SetString(PyExc_ValueError, "monomial outside algebra width");
            return NULL;
        }
        terms[count++] = (uint64_t)term;
    }
    Py_DECREF(fast);
    if (check_idle(m) < 0) {
        free(terms);
        return NULL;
    }
    if (count > 0) {
        qsort(terms, (size_t)count, sizeof(uint64_t), compare_uint64);
        /* Duplicates would need parity cancellation; the caller passes distinct masks. */
        {
            uint32_t unique = 1;

            for (uint32_t i = 1; i < count; i++) {
                if (terms[i] != terms[unique - 1]) {
                    terms[unique++] = terms[i];
                }
            }
            count = unique;
        }
        if (check_time_now(m) < 0) {
            free(terms);
            return NULL;
        }
        if (build_rec(m, terms, count, 0, &out) < 0) {
            free(terms);
            handle_manager_error(m);
            return NULL;
        }
    }
    free(terms);
    return PyLong_FromUnsignedLong(out);
}

/* Minimum-degree monomial of every node, compared as (degree, mask) like the Python
 * implementation. Children have smaller ids, so one ascending pass over the nodes created
 * since the last call extends the arrays; callers that never ask pay nothing. */
static int min_fill(Manager *m)
{
    if (m->min_capacity < m->count) {
        uint32_t capacity = m->capacity;
        uint32_t *degrees;

        if (check_bytes(m, manager_bytes_for(m, m->capacity, m->hash_capacity,
                                             m->cache_capacity, capacity)) < 0) {
            handle_manager_error(m);
            return -1;
        }
        degrees = realloc(m->min_degrees, (size_t)capacity * sizeof(uint32_t));
        uint64_t *masks;

        if (degrees == NULL) {
            PyErr_NoMemory();
            return -1;
        }
        m->min_degrees = degrees;
        masks = realloc(m->min_masks, (size_t)capacity * sizeof(uint64_t));
        if (masks == NULL) {
            PyErr_NoMemory();
            return -1;
        }
        m->min_masks = masks;
        if (m->width > 64) {
            masks = realloc(m->min_masks_high, (size_t)capacity * sizeof(uint64_t));
            if (masks == NULL) {
                PyErr_NoMemory();
                return -1;
            }
            m->min_masks_high = masks;
        }
        m->min_capacity = capacity;
    }
    if (m->min_filled < 2) {
        m->min_degrees[0] = UINT32_MAX;
        m->min_masks[0] = 0;
        m->min_degrees[1] = 0;
        m->min_masks[1] = 0;
        if (m->min_masks_high != NULL) {
            m->min_masks_high[0] = 0;
            m->min_masks_high[1] = 0;
        }
        m->min_filled = 2;
    }
    for (uint32_t id = m->min_filled; id < m->count; id++) {
        const Node *current = &m->nodes[id];

        if ((id & 0x3FF) == 0 && check_time(m) < 0) {
            handle_manager_error(m);
            return -1;
        }
        uint32_t hi_degree = m->min_degrees[current->hi];
        uint64_t hi_mask = m->min_masks[current->hi] | m->var_of_level[current->level];
        uint64_t hi_high = m->min_masks_high == NULL ? 0 :
            m->min_masks_high[current->hi] | m->var_high_of_level[current->level];
        uint32_t best = hi_degree == UINT32_MAX ? UINT32_MAX : hi_degree + 1;

        m->min_degrees[id] = best;
        m->min_masks[id] = hi_mask;
        if (m->min_masks_high != NULL) m->min_masks_high[id] = hi_high;
        if (current->lo != 0) {
            uint32_t lo_degree = m->min_degrees[current->lo];
            uint64_t lo_mask = m->min_masks[current->lo];
            uint64_t lo_high = m->min_masks_high == NULL ? 0 : m->min_masks_high[current->lo];

            if (lo_degree < best || (lo_degree == best &&
                (lo_high < hi_high || (lo_high == hi_high && lo_mask < hi_mask)))) {
                m->min_degrees[id] = lo_degree;
                m->min_masks[id] = lo_mask;
                if (m->min_masks_high != NULL) m->min_masks_high[id] = lo_high;
            }
        }
    }
    m->min_filled = m->count;
    return 0;
}

static PyObject *manager_min_monomial(Manager *m, PyObject *arg)
{
    uint32_t node;

    if (check_time_now(m) < 0) {
        return NULL;
    }

    if (parse_node(m, arg, &node) < 0) {
        return NULL;
    }
    if (min_fill(m) < 0) {
        return NULL;
    }
    if (m->min_degrees[node] == UINT32_MAX) {
        Py_RETURN_NONE;
    }
    return mask_to_python(m->min_masks[node],
                          m->min_masks_high == NULL ? 0 : m->min_masks_high[node]);
}

/* ---------------------------------------------------- exact variable renaming */

#define RENAME_NEEDS_SUBSTITUTION 1

/* Renaming maps one variable level to another. Only the level of each node changes; ``lo`` and ``hi``
 * are re-interned because two children that sat at different levels may become siblings after the
 * map, and identical nodes must stay identical.
 *
 * ## The admissible maps, and why the check is on the *reachable* support
 *
 * ``mk`` assumes a node's children are at strictly greater levels; that invariant is what makes the
 * diagram canonical and every recursion terminate. A map therefore has to be strictly increasing on
 * the levels that actually occur in the reachable sub-DAG. Checking that on all ``m->width`` levels
 * instead would reject the case this primitive exists for: the x->y map sends data level i to i+n
 * and ancilla level n+j to j, which is not monotone over the whole width, yet data levels never
 * appear below ancilla levels in an x-half diagram because a measured ancilla is reset to zero and
 * contributes no monomial.
 *
 * Strict increase on the reachable set gives injectivity there for free, and it is exactly the
 * hypothesis ``mk`` needs -- nothing more, nothing less. A map that violates it is refused with a
 * ValueError rather than silently producing a node whose children are ordered wrongly, which would
 * put two handles for the same polynomial into one manager.
 *
 * The memo is keyed by node id inside this one call: a node is visited at most once, so cost is
 * linear in the reachable diagram, not in the full manager. No node id is exposed that did not
 * already exist. */

static int rename_check_map(Manager *m, uint32_t node, const int32_t *map)
{
    unsigned char present[MAX_WIDTH];
    unsigned char *seen;
    uint32_t *stack;
    uint32_t used = 0;
    int32_t previous = -1;
    int collides = 0;

    memset(present, 0, sizeof(present));
    if (node < 2) {
        return 0;
    }
    seen = calloc((size_t)m->count, 1);
    stack = malloc((size_t)m->count * sizeof(uint32_t));
    if (seen == NULL || stack == NULL) {
        free(seen);
        free(stack);
        m->error_nomem = 1;
        return -1;
    }
    /* One visit per node id, so both buffers are exactly the size of the node table. */
    stack[used++] = node;
    seen[node] = 1;
    while (used > 0) {
        uint32_t current = stack[--used];
        uint32_t children[2];
        uint32_t count = 0;

        if (current < 2) {
            continue;
        }
        present[m->nodes[current].level] = 1;
        children[count++] = m->nodes[current].lo;
        children[count++] = m->nodes[current].hi;
        for (uint32_t i = 0; i < count; i++) {
            uint32_t child = children[i];

            if (child >= 2 && !seen[child]) {
                seen[child] = 1;
                stack[used++] = child;
            }
        }
    }
    free(seen);
    free(stack);
    for (uint32_t level = 0; level < m->width; level++) {
        int32_t image;

        if (!present[level]) {
            /* The level never occurs, so its image cannot break the invariant. */
            continue;
        }
        image = map[level];
        if (image == previous) {
            collides = 1;
        } else if (image < previous) {
            PyErr_Format(PyExc_ValueError,
                         "rename map is not order preserving on the reachable levels: "
                         "level %u -> %d maps below the image of a lower reachable level (%d)",
                         level, image, previous);
            return -1;
        }
        previous = image;
    }
    return collides ? RENAME_NEEDS_SUBSTITUTION : 0;
}

static int rename_rec(Manager *m, uint32_t node, const int32_t *map, uint32_t *memo,
                      unsigned char *done, uint32_t *out)
{
    uint32_t lo, hi, new_level;

    if (node < 2) {
        *out = node;
        return 0;
    }
    if (done[node]) {
        *out = memo[node];
        return 0;
    }
    if (tick(m) < 0) {
        return -1;
    }
    if (rename_rec(m, m->nodes[node].lo, map, memo, done, &lo) < 0
        || rename_rec(m, m->nodes[node].hi, map, memo, done, &hi) < 0) {
        return -1;
    }
    new_level = (uint32_t)map[m->nodes[node].level];
    if (mk(m, new_level, lo, hi, out) < 0) {
        return -1;
    }
    memo[node] = *out;
    done[node] = 1;
    return 0;
}

/* ------------------------------------------------- Boolean substitution fallback */

/* A map that collapses two reachable levels is not a reordering any more: substituting x_i and x_j
 * by the same variable turns a product x_i x_j into that single variable, because the ring is
 * x^2 = x. The level rewrite cannot express that -- it would build a node whose level equals its
 * child's -- so the family is rebuilt monomial by monomial with idempotence applied.
 *
 * The recursion returns the substituted image of one node. ``lo`` is multiplied by the negated
 * variable (1 + x) and ``hi`` by the variable, which is the Shannon expansion of the family in the
 * ZDD encoding, so the identity holds for every node, not only for leaves. */

static int subst_rec(Manager *m, uint32_t node, const int32_t *map, uint32_t *memo,
                     unsigned char *done, uint32_t *out)
{
    uint32_t lo, hi, variable, upper, combined;

    if (node < 2) {
        *out = node;
        return 0;
    }
    if (done[node]) {
        *out = memo[node];
        return 0;
    }
    if (tick(m) < 0) {
        return -1;
    }
    if (subst_rec(m, m->nodes[node].lo, map, memo, done, &lo) < 0
        || subst_rec(m, m->nodes[node].hi, map, memo, done, &hi) < 0) {
        return -1;
    }
    /* A ZDD node at level ``v`` denotes ``lo ∪ {v ∪ S : S ∈ hi}``: the low child is the family of
     * monomials that do **not** contain ``v``, the high child those that do. Substituting a variable
     * map therefore gives ``subst(lo) ∪ {v' ∪ subst(S) : S ∈ hi}`` -- the high child is multiplied by
     * the image variable, not added to it. Multiplication applies Boolean idempotence, so a monomial
     * that already contains ``v'`` is unchanged, which is exactly x^2 = x. */
    if (mk(m, (uint32_t)map[m->nodes[node].level], 0, 1, &variable) < 0) {
        return -1;
    }
    if (product_rec(m, variable, hi, &upper) < 0) {
        return -1;
    }
    if (xor_rec(m, lo, upper, &combined) < 0) {
        return -1;
    }
    memo[node] = combined;
    done[node] = 1;
    *out = combined;
    return 0;
}

static int rename_by_substitution(Manager *m, uint32_t node, const int32_t *map, uint32_t *out)
{
    uint32_t *memo = calloc((size_t)m->count, sizeof(uint32_t));
    unsigned char *done = calloc((size_t)m->count, 1);
    int status;

    if (memo == NULL || done == NULL) {
        free(memo);
        free(done);
        m->error_nomem = 1;
        return -1;
    }
    m->busy = 1;
    Py_BEGIN_ALLOW_THREADS
    status = subst_rec(m, node, map, memo, done, out);
    Py_END_ALLOW_THREADS
    m->busy = 0;
    free(memo);
    free(done);
    return status;
}

static int rename_prepare(Manager *m, uint32_t node, const int32_t *map, uint32_t *memo,
                          unsigned char *done, uint32_t *out)
{
    int checked = rename_check_map(m, node, map);

    if (checked < 0 || checked == RENAME_NEEDS_SUBSTITUTION) {
        return checked;
    }
    m->busy = 1;
    Py_BEGIN_ALLOW_THREADS
    checked = rename_rec(m, node, map, memo, done, out);
    Py_END_ALLOW_THREADS
    m->busy = 0;
    return checked;
}

static PyObject *manager_rename(Manager *m, PyObject *args)
{
    PyObject *node_obj, *map_obj;
    PyObject *fast = NULL;
    uint32_t node, out;
    int32_t map[MAX_WIDTH];
    uint32_t *memo = NULL;
    unsigned char *done = NULL;
    Py_ssize_t n;
    int status = -1;

    if (!PyArg_ParseTuple(args, "OO:rename", &node_obj, &map_obj)) {
        return NULL;
    }
    if (parse_node(m, node_obj, &node) < 0) {
        return NULL;
    }
    fast = PySequence_Fast(map_obj, "rename map must be a sequence of level indices");
    if (fast == NULL) {
        return NULL;
    }
    n = PySequence_Fast_GET_SIZE(fast);
    if (n != (Py_ssize_t)m->width) {
        PyErr_Format(PyExc_ValueError,
                     "rename map must have one entry per variable (%u), got %zd", m->width, n);
        goto done;
    }
    for (Py_ssize_t i = 0; i < n; i++) {
        long level = PyLong_AsLong(PySequence_Fast_GET_ITEM(fast, i));

        if (level == -1 && PyErr_Occurred()) {
            goto done;
        }
        if (level < 0 || level >= (long)m->width) {
            PyErr_SetString(PyExc_ValueError, "rename target outside algebra width");
            goto done;
        }
        map[i] = (int32_t)level;
    }
    /* Converting the map ran arbitrary Python (an iterator, an ``__index__``), which can release
     * the GIL: another thread may have started a simulation on this manager since ``parse_node``
     * checked. Check again before touching the tables, as the other methods do. */
    if (check_idle(m) < 0) {
        goto done;
    }
    memo = calloc((size_t)m->count, sizeof(uint32_t));
    done = calloc((size_t)m->count, 1);
    if (memo == NULL || done == NULL) {
        PyErr_NoMemory();
        goto done;
    }
    status = rename_prepare(m, node, map, memo, done, &out);
    if (status == RENAME_NEEDS_SUBSTITUTION) {
        /* The map collapses two reachable levels, so the monomial family has to be rebuilt with
         * Boolean idempotence (x*x = x) instead of a structural level rewrite. Same public
         * semantics, canonical result. */
        status = rename_by_substitution(m, node, map, &out);
        if (status < 0) {
            handle_manager_error(m);
            goto done;
        }
        Py_DECREF(fast);
        free(memo);
        free(done);
        return PyLong_FromUnsignedLong(out);
    }
    if (status < 0) {
        /* Validation may already have raised ValueError; preserve that exception.
         * Recursive operations instead record time/node/memory failures in the
         * manager while the GIL is released, and must surface the typed budget
         * exception explicitly before returning NULL to Python. */
        if (!PyErr_Occurred()) {
            handle_manager_error(m);
        }
        goto done;
    }
    Py_DECREF(fast);
    free(memo);
    free(done);
    return PyLong_FromUnsignedLong(out);

done:
    Py_XDECREF(fast);
    free(memo);
    free(done);
    return NULL;
}

typedef struct { uint64_t low, high; } LevelSupport;

static int rename_support_rec(Manager *m, uint32_t node, LevelSupport *support,
                              unsigned char *known)
{
    Node current;
    if (node < 2 || known[node]) return 0;
    if (tick(m) < 0) return -1;
    current = m->nodes[node];
    if (rename_support_rec(m, current.lo, support, known) < 0
        || rename_support_rec(m, current.hi, support, known) < 0) return -1;
    support[node].low = support[current.lo].low | support[current.hi].low;
    support[node].high = support[current.lo].high | support[current.hi].high;
    if (current.level < 64) support[node].low |= UINT64_C(1) << current.level;
    else support[node].high |= UINT64_C(1) << (current.level - 64);
    known[node] = 1;
    return 0;
}

static int rename_validate_support(Manager *m, LevelSupport support, const int32_t *map)
{
    int32_t previous = -1;
    int collides = 0;
    for (uint32_t level = 0; level < m->width; level++) {
        uint64_t bits = level < 64 ? support.low : support.high;
        if (!(bits & (UINT64_C(1) << (level & 63)))) continue;
        if (map[level] < previous) {
            PyErr_Format(PyExc_ValueError,
                         "rename map is not order preserving on the reachable levels: "
                         "level %u -> %d maps below the image of a lower reachable level (%d)",
                         level, map[level], previous);
            return -1;
        }
        if (map[level] == previous) collides = 1;
        previous = map[level];
    }
    return collides ? RENAME_NEEDS_SUBSTITUTION : 0;
}

/* A batch shares transformed nodes, but admissibility remains per root: a
 * permutation may reverse the union of two singleton supports while each
 * singleton is perfectly admissible. Validate every root before interning. */
static PyObject *manager_rename_many(Manager *m, PyObject *args)
{
    PyObject *roots_obj, *map_obj, *roots = NULL, *mapping = NULL, *result = NULL;
    uint32_t *ids = NULL, *memo = NULL, *outputs = NULL;
    unsigned char *done = NULL, *modes = NULL;
    LevelSupport *supports = NULL;
    int32_t map[MAX_WIDTH];
    Py_ssize_t n;
    int status = 0;

    if (!PyArg_ParseTuple(args, "OO:rename_many", &roots_obj, &map_obj)
        || check_idle(m) < 0 || check_time_now(m) < 0) return NULL;
    /* One conversion at a time: converting the map while the roots' TypeError is pending would
     * call back into Python with an exception set (a SystemError for an iterator argument). */
    roots = PySequence_Fast(roots_obj, "roots must be a sequence of node ids");
    if (roots == NULL) goto done;
    mapping = PySequence_Fast(map_obj, "rename map must be a sequence of level indices");
    if (mapping == NULL) goto done;
    if (PySequence_Fast_GET_SIZE(mapping) != m->width) {
        PyErr_SetString(PyExc_ValueError, "rename map must have one entry per variable");
        goto done;
    }
    for (uint32_t i = 0; i < m->width; i++) {
        long level = PyLong_AsLong(PySequence_Fast_GET_ITEM(mapping, i));
        if (level == -1 && PyErr_Occurred()) goto done;
        if (level < 0 || level >= m->width) {
            PyErr_SetString(PyExc_ValueError, "rename target outside algebra width");
            goto done;
        }
        map[i] = (int32_t)level;
    }
    n = PySequence_Fast_GET_SIZE(roots);
    ids = malloc((size_t)(n ? n : 1) * sizeof(uint32_t));
    outputs = malloc((size_t)(n ? n : 1) * sizeof(uint32_t));
    modes = malloc((size_t)(n ? n : 1));
    if (ids == NULL || outputs == NULL || modes == NULL) {
        PyErr_NoMemory(); goto done;
    }
    for (Py_ssize_t i = 0; i < n; i++)
        if (parse_node(m, PySequence_Fast_GET_ITEM(roots, i), &ids[i]) < 0) goto done;
    if (check_idle(m) < 0) goto done;
    memo = calloc((size_t)m->count, sizeof(uint32_t));
    done = calloc((size_t)m->count, 1);
    supports = calloc((size_t)m->count, sizeof(LevelSupport));
    if (memo == NULL || done == NULL || supports == NULL) { PyErr_NoMemory(); goto done; }
    m->busy = 1;
    Py_BEGIN_ALLOW_THREADS
    for (Py_ssize_t i = 0; i < n && status == 0; i++)
        status = rename_support_rec(m, ids[i], supports, done);
    Py_END_ALLOW_THREADS
    m->busy = 0;
    if (status < 0) { handle_manager_error(m); goto done; }
    for (Py_ssize_t i = 0; i < n; i++) {
        int checked = rename_validate_support(m, supports[ids[i]], map);
        if (checked < 0) {
            if (!PyErr_Occurred()) handle_manager_error(m);
            goto done;
        }
        modes[i] = (unsigned char)checked;
    }
    memset(done, 0, (size_t)m->count);
    m->busy = 1;
    Py_BEGIN_ALLOW_THREADS
    for (Py_ssize_t i = 0; i < n && status == 0; i++) {
        status = modes[i] == RENAME_NEEDS_SUBSTITUTION
            ? subst_rec(m, ids[i], map, memo, done, &outputs[i])
            : rename_rec(m, ids[i], map, memo, done, &outputs[i]);
    }
    Py_END_ALLOW_THREADS
    m->busy = 0;
    if (status < 0) { handle_manager_error(m); goto done; }
    if (check_time_now(m) < 0) goto done;
    result = PyList_New(n);
    if (result == NULL) goto done;
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *value = PyLong_FromUnsignedLong(outputs[i]);
        if (value == NULL) { Py_CLEAR(result); goto done; }
        PyList_SET_ITEM(result, i, value);
    }
done:
    Py_XDECREF(roots); Py_XDECREF(mapping);
    free(ids); free(outputs); free(modes); free(memo); free(done); free(supports);
    return result;
}

static PyObject *manager_size(Manager *m, PyObject *arg)
{
    uint32_t node;
    unsigned char *seen;
    uint32_t *stack;
    uint32_t used = 0, visited = 0;

    if (check_time_now(m) < 0) {
        return NULL;
    }
    if (parse_node(m, arg, &node) < 0) {
        return NULL;
    }
    if (node < 2) {
        return PyLong_FromLong(0);
    }
    seen = calloc((size_t)m->count, 1);
    stack = malloc((size_t)m->count * sizeof(uint32_t));
    if (seen == NULL || stack == NULL) {
        free(seen);
        free(stack);
        PyErr_NoMemory();
        return NULL;
    }
    stack[used++] = node;
    while (used > 0) {
        uint32_t current = stack[--used];

        if ((visited & 0x3FF) == 0 && check_time(m) < 0) {
            free(seen);
            free(stack);
            handle_manager_error(m);
            return NULL;
        }
        if (current < 2 || seen[current]) {
            continue;
        }
        seen[current] = 1;
        visited++;
        stack[used++] = m->nodes[current].lo;
        stack[used++] = m->nodes[current].hi;
    }
    free(stack);
    free(seen);
    return PyLong_FromUnsignedLong(visited);
}

static PyObject *manager_cache_info(Manager *m, PyObject *unused)
{
    (void)unused;
    if (check_idle(m) < 0) {
        return NULL;
    }
    /* ``misses`` counts every recursion that missed the cache (xor and product), i.e. the work
     * actually done; in lossless mode it equals the number of stored entries. ``capacity`` is
     * what is allocated *now*; in lossy mode it grows lazily up to ``limit``. */
    return Py_BuildValue("{s:O,s:K,s:K,s:K}", "lossy", m->cache_lossy ? Py_True : Py_False,
                         "capacity", (unsigned long long)m->cache_capacity,
                         "limit", (unsigned long long)(m->cache_lossy ? m->cache_wanted : 0),
                         "misses", (unsigned long long)m->ticks);
}

/* Exact live-node count: the size of the union of the DAGs reachable from ``roots``.
 *
 * ``manager.size(root)`` walks one DAG, so summing it over several roots counts a shared node
 * once per root -- an over-count, i.e. an *upper* bound on the union, and the ZDD of the union of
 * the families is
 * *not* the union of the DAGs (a node of one root need not occur in the diagram of the union).
 * The only correct way is to mark the identifiers actually reached, which is what this does. A
 * visitor is O(nodes + edges) time and needs one byte per node; it is a diagnostic, not a hot
 * path. */
static PyObject *manager_reachable_union(Manager *m, PyObject *args)
{
    PyObject *fast;
    Py_ssize_t count;
    uint32_t *roots = NULL;
    unsigned char *seen = NULL;
    uint32_t *stack = NULL;
    Py_ssize_t used = 0;
    unsigned long long live = 0, edges = 0;
    PyObject *result = NULL;

    if (!PyArg_ParseTuple(args, "O:reachable_union", &fast)) {
        return NULL;
    }
    fast = PySequence_Fast(fast, "roots must be a sequence of node ids");
    if (fast == NULL) {
        return NULL;
    }
    count = PySequence_Fast_GET_SIZE(fast);
    if (check_idle(m) < 0) {
        Py_DECREF(fast);
        return NULL;
    }
    if (count > 0) {
        roots = malloc((size_t)count * sizeof(uint32_t));
        if (roots == NULL) {
            Py_DECREF(fast);
            return PyErr_NoMemory();
        }
        for (Py_ssize_t i = 0; i < count; i++) {
            uint32_t id;

            if (parse_node_id(PySequence_Fast_GET_ITEM(fast, i), &id) < 0) {
                goto done;
            }
            if (id >= m->count) {
                PyErr_SetString(PyExc_ValueError, "node id outside this manager");
                goto done;
            }
            roots[i] = id;
        }
    }
    Py_DECREF(fast);
    fast = NULL;
    seen = calloc((size_t)m->count + 1, 1);
    stack = malloc(((size_t)m->count * 2 + (size_t)count + 1) * sizeof(uint32_t));
    if (seen == NULL || stack == NULL) {
        PyErr_NoMemory();
        goto done;
    }
    for (Py_ssize_t i = 0; i < count; i++) {
        stack[used++] = roots[i];
    }
    while (used > 0) {
        uint32_t current = stack[--used];

        if (current < 2 || seen[current]) {
            continue;
        }
        seen[current] = 1;
        live++;
        edges += 2;
        stack[used++] = m->nodes[current].lo;
        stack[used++] = m->nodes[current].hi;
    }
    result = Py_BuildValue("{s:K,s:K,s:K,s:K}", "live", live, "edges", edges,
                           "created", (unsigned long long)(m->count - 2),
                           "roots", (unsigned long long)count);
done:
    free(roots);
    free(seen);
    free(stack);
    Py_XDECREF(fast);
    return result;
}

static PyObject *manager_node_count(Manager *m, PyObject *unused)
{
    if (check_idle(m) < 0) {
        return NULL;
    }
    /* Same definition as the Python backend: internal nodes in the unique table. */
    (void)unused;
    return PyLong_FromUnsignedLong(m->count - 2);
}

/* A private copy of an integer sequence as uint32. Buffers are copied while the GIL is held,
 * so nothing the caller can mutate is read once the GIL is released, and alignment of the
 * exporter is irrelevant. Only 1-D buffers of 4-byte unsigned items are taken as raw data;
 * anything else (other widths, signed items, plain lists) goes through the sequence
 * protocol, where values outside the uint32 range saturate to UINT32_MAX so that the later
 * range checks reject them with their usual message. */
typedef struct {
    uint32_t *data;
    Py_ssize_t size;
} U32Array;

static int is_u32_buffer(const Py_buffer *view)
{
    const char *format = view->format;
    const uint16_t one = 1;
    int little = *(const unsigned char *)&one == 1;

    if (view->ndim != 1 || view->itemsize != 4 || format == NULL) {
        return 0;
    }
    if (*format == '@' || *format == '=') {
        format++;
    } else if (*format == '<' || *format == '>' || *format == '!') {
        if ((*format == '<') != (little != 0)) {
            return 0;
        }
        format++;
    }
    return (format[0] == 'I' || format[0] == 'L') && format[1] == '\0';
}

static int u32_from_object(U32Array *out, PyObject *obj, const char *message)
{
    PyObject *fast;
    Py_ssize_t n;

    out->data = NULL;
    out->size = 0;
    if (PyObject_CheckBuffer(obj)) {
        Py_buffer view;

        if (PyObject_GetBuffer(obj, &view, PyBUF_FORMAT | PyBUF_C_CONTIGUOUS) == 0) {
            if (is_u32_buffer(&view)) {
                n = view.len / 4;
                if (n > 0) {
                    out->data = malloc((size_t)view.len);
                    if (out->data == NULL) {
                        PyBuffer_Release(&view);
                        PyErr_NoMemory();
                        return -1;
                    }
                    memcpy(out->data, view.buf, (size_t)view.len);
                }
                out->size = n;
                PyBuffer_Release(&view);
                return 0;
            }
            PyBuffer_Release(&view);
        } else if (PyErr_ExceptionMatches(PyExc_BufferError)) {
            PyErr_Clear();
        } else {
            return -1;
        }
    }
    fast = PySequence_Fast(obj, message);
    if (fast == NULL) {
        return -1;
    }
    n = PySequence_Fast_GET_SIZE(fast);
    if (n > 0) {
        out->data = malloc((size_t)n * sizeof(uint32_t));
        if (out->data == NULL) {
            Py_DECREF(fast);
            PyErr_NoMemory();
            return -1;
        }
    }
    for (Py_ssize_t i = 0; i < n; i++) {
        long long value = PyLong_AsLongLong(PySequence_Fast_GET_ITEM(fast, i));

        if (value == -1 && PyErr_Occurred()) {
            free(out->data);
            out->data = NULL;
            Py_DECREF(fast);
            return -1;
        }
        out->data[i] = (value < 0 || value > (long long)UINT32_MAX) ? UINT32_MAX
                                                                    : (uint32_t)value;
    }
    out->size = n;
    Py_DECREF(fast);
    return 0;
}

/* Applies a batch of X/CX/MCX gates to a state list and returns ``(state, peak_terms,
 * products)``. ``controls`` and ``offsets`` delimit the control indices of each gate in the
 * flat ``control_indices`` array; this removes one Python-level call per gate, which dominates
 * on small circuits. ``state`` may be None for the identity variables.
 *
 * All arguments are copied and validated while the GIL is held; the gate loop then runs without
 * it, so independent managers simulate in parallel. A manager is not shared: while its loop
 * runs, every method of that manager raises RuntimeError (see ``busy``). */
static PyObject *manager_simulate(Manager *m, PyObject *args)
{
    PyObject *state_obj, *indices_obj, *offsets_obj, *targets_obj;
    U32Array given = {NULL, 0}, indices = {NULL, 0}, offsets = {NULL, 0}, targets = {NULL, 0};
    uint32_t *state = NULL, *order = NULL;
    uint32_t max_factors = 0;
    Py_ssize_t ngates;
    int64_t peak_terms = -1;
    uint64_t products = 0;
    int status = 0;
    PyObject *result = NULL;

    if (!PyArg_ParseTuple(args, "OOOO:simulate", &state_obj, &indices_obj, &offsets_obj,
                          &targets_obj)) {
        return NULL;
    }
    if (check_time_now(m) < 0) {
        return NULL;
    }
    if (check_idle(m) < 0) {
        return NULL;
    }
    if (state_obj != Py_None
        && u32_from_object(&given, state_obj, "state must be a sequence of node ids") < 0) {
        goto done;
    }
    if (u32_from_object(&indices, indices_obj, "control indices must be a sequence") < 0
        || u32_from_object(&offsets, offsets_obj, "offsets must be a sequence") < 0
        || u32_from_object(&targets, targets_obj, "targets must be a sequence") < 0) {
        goto done;
    }
    /* Converting the arguments may have run Python code on another thread. */
    if (check_idle(m) < 0) {
        goto done;
    }

    ngates = targets.size;
    if (offsets.size != ngates + 1) {
        PyErr_SetString(PyExc_ValueError, "offsets must have one more entry than gates");
        goto done;
    }
    if (state_obj != Py_None && given.size != (Py_ssize_t)m->width) {
        PyErr_SetString(PyExc_ValueError, "state length must equal the manager width");
        goto done;
    }
    for (Py_ssize_t i = 0; i < indices.size; i++) {
        if (indices.data[i] >= m->width) {
            PyErr_SetString(PyExc_ValueError, "control outside algebra width");
            goto done;
        }
    }
    if (offsets.data[0] != 0) {
        PyErr_SetString(PyExc_ValueError, "gate description outside bounds");
        goto done;
    }
    for (Py_ssize_t gate = 0; gate < ngates; gate++) {
        uint32_t start = offsets.data[gate], stop = offsets.data[gate + 1];
        uint32_t target = targets.data[gate];

        if (stop < start || (Py_ssize_t)stop > indices.size || target >= m->width) {
            PyErr_SetString(PyExc_ValueError, "gate description outside bounds");
            goto done;
        }
        for (uint32_t k = start; k < stop; k++) {
            if (indices.data[k] == target) {
                PyErr_SetString(PyExc_ValueError, "gate description outside bounds");
                goto done;
            }
        }
        if (stop - start > max_factors) {
            max_factors = stop - start;
        }
    }

    state = malloc((size_t)m->width * sizeof(uint32_t));
    order = malloc((size_t)(max_factors ? max_factors : 1) * sizeof(uint32_t));
    if (state == NULL || order == NULL) {
        PyErr_NoMemory();
        goto done;
    }
    if (state_obj == Py_None) {
        for (uint32_t i = 0; i < m->width; i++) {
            if (mk(m, (uint32_t)m->level_of[i], 0, 1, &state[i]) < 0) {
                handle_manager_error(m);
                goto done;
            }
        }
    } else {
        for (uint32_t i = 0; i < m->width; i++) {
            if (given.data[i] >= m->count) {
                PyErr_SetString(PyExc_ValueError, "node id outside this manager");
                goto done;
            }
            state[i] = given.data[i];
        }
    }

    m->busy = 1;
    Py_BEGIN_ALLOW_THREADS
    for (Py_ssize_t gate = 0; gate < ngates && status == 0; gate++) {
        uint32_t start = offsets.data[gate], stop = offsets.data[gate + 1];
        uint32_t target = targets.data[gate];
        uint32_t control = 1, updated;

        /* Check once per gate when the list is short (a one-gate call must not exceed its
         * deadline silently), and every 64 gates otherwise. */
        if ((ngates <= 64 || ((gate + 1) & 63) == 0) && check_time(m) < 0) {
            status = -1;
            break;
        }
        if (stop > start) {
            /* Multiply in increasing term count, as the Python backend does, so that
             * intermediate diagrams have the same sizes. */
            uint32_t count = stop - start;

            products++;
            for (uint32_t i = 0; i < count; i++) {
                order[i] = i;
            }
            for (uint32_t i = 1; i < count; i++) {
                uint32_t position = order[i];
                int64_t weight = m->terms[state[indices.data[start + position]]];
                uint32_t j = i;

                while (j > 0 && m->terms[state[indices.data[start + order[j - 1]]]] > weight) {
                    order[j] = order[j - 1];
                    j--;
                }
                order[j] = position;
            }
            for (uint32_t i = 0; i < count; i++) {
                if (product_rec(m, control, state[indices.data[start + order[i]]], &control) < 0
                    || check_terms(m, control) < 0) {
                    status = -1;
                    break;
                }
            }
            if (status != 0) {
                break;
            }
        }
        if (xor_rec(m, state[target], control, &updated) < 0 || check_terms(m, updated) < 0) {
            status = -1;
            break;
        }
        state[target] = updated;
        if (m->terms[updated] > peak_terms) {
            peak_terms = m->terms[updated];
        }
    }
    Py_END_ALLOW_THREADS
    m->busy = 0;
    if (status < 0) {
        handle_manager_error(m);
        goto done;
    }
    /* A finished computation that ran past its deadline is not reported as a result. */
    if (check_time_now(m) < 0) {
        goto done;
    }

    {
        PyObject *list = PyList_New((Py_ssize_t)m->width);
        PyObject *peak, *count;

        if (list == NULL) {
            goto done;
        }
        for (uint32_t i = 0; i < m->width; i++) {
            PyObject *item = PyLong_FromUnsignedLong(state[i]);

            if (item == NULL) {
                Py_DECREF(list);
                goto done;
            }
            PyList_SET_ITEM(list, (Py_ssize_t)i, item);
        }
        peak = peak_terms >= 0 ? PyLong_FromLongLong(peak_terms)
                               : (Py_INCREF(Py_None), Py_None);
        count = PyLong_FromUnsignedLongLong(products);
        if (peak == NULL || count == NULL) {
            Py_DECREF(list);
            Py_XDECREF(peak);
            Py_XDECREF(count);
            goto done;
        }
        result = PyTuple_Pack(3, list, peak, count);
        Py_DECREF(list);
        Py_DECREF(peak);
        Py_DECREF(count);
    }

done:
    free(given.data);
    free(indices.data);
    free(offsets.data);
    free(targets.data);
    free(state);
    free(order);
    return result;
}

/* Same ordered product used by the classical loop, with physical wire count
 * independent of the number of symbolic variables in the manager. */
static int hmr_product(Manager *m, const uint32_t *state, const uint32_t *qubits,
                       uint32_t count, uint32_t *order, uint32_t *out)
{
    *out = 1;
    for (uint32_t i = 0; i < count; i++) order[i] = i;
    for (uint32_t i = 1; i < count; i++) {
        uint32_t position = order[i], j = i;
        int64_t weight = m->terms[state[qubits[position]]];
        while (j > 0 && m->terms[state[qubits[order[j - 1]]]] > weight) {
            order[j] = order[j - 1]; j--;
        }
        order[j] = position;
    }
    for (uint32_t i = 0; i < count && *out != 0; i++)
        if (product_rec(m, *out, state[qubits[order[i]]], out) < 0) return -1;
    return 0;
}

/* Opcodes: 0=MCX (target last), 1=MCZ, 2=fresh HMR, 3=MCZ_IF.
 * Every buffer is copied and validated before releasing the GIL. */
static PyObject *manager_simulate_hmr(Manager *m, PyObject *args)
{
    PyObject *state_obj, *phase_obj, *coeff_obj, *ops_obj, *indices_obj, *offsets_obj, *outcomes_obj;
    U32Array state = {NULL, 0}, coeff = {NULL, 0}, ops = {NULL, 0}, indices = {NULL, 0};
    U32Array offsets = {NULL, 0}, outcomes = {NULL, 0};
    uint32_t phase, *coefficients = NULL, *order = NULL, max_factors = 0;
    Py_ssize_t events, capacity;
    int64_t peak = -1;
    uint64_t products = 0;
    int status = 0;
    PyObject *result = NULL, *out_state = NULL, *out_coeff = NULL, *out_phase = NULL;
    PyObject *out_peak = NULL, *out_products = NULL;

    if (!PyArg_ParseTuple(args, "OOOOOOO:simulate_hmr", &state_obj, &phase_obj,
            &coeff_obj, &ops_obj, &indices_obj, &offsets_obj, &outcomes_obj)
        || check_idle(m) < 0 || check_time_now(m) < 0) return NULL;
    if (parse_node(m, phase_obj, &phase) < 0
        || u32_from_object(&state, state_obj, "state must be a sequence of node ids") < 0
        || u32_from_object(&coeff, coeff_obj, "coefficients must be a sequence of node ids") < 0
        || u32_from_object(&ops, ops_obj, "opcodes must be a sequence") < 0
        || u32_from_object(&indices, indices_obj, "indices must be a sequence") < 0
        || u32_from_object(&offsets, offsets_obj, "offsets must be a sequence") < 0
        || u32_from_object(&outcomes, outcomes_obj, "outcomes must be a sequence") < 0)
        goto done;
    if (check_idle(m) < 0) goto done;
    if (state.size < 1 || offsets.size != ops.size + 1 || outcomes.size != ops.size
        || offsets.data[0] != 0 || offsets.data[ops.size] != indices.size) {
        PyErr_SetString(PyExc_ValueError, "invalid HMR buffer lengths or offsets"); goto done;
    }
    for (Py_ssize_t i = 0; i < state.size; i++) {
        if (state.data[i] >= m->count) {
            PyErr_SetString(PyExc_ValueError, "node id outside this manager"); goto done;
        }
    }
    for (Py_ssize_t i = 0; i < coeff.size; i++) {
        if (coeff.data[i] >= m->count) {
            PyErr_SetString(PyExc_ValueError, "node id outside this manager"); goto done;
        }
    }
    for (Py_ssize_t i = 0; i < indices.size; i++) {
        if (indices.data[i] >= state.size) {
            PyErr_SetString(PyExc_ValueError, "HMR wire outside physical state"); goto done;
        }
    }
    events = coeff.size;
    for (Py_ssize_t i = 0; i < ops.size; i++) {
        uint32_t start = offsets.data[i], stop = offsets.data[i + 1], op = ops.data[i];
        if (stop < start || stop > indices.size || stop == start || op > 3) {
            PyErr_SetString(PyExc_ValueError, "invalid HMR opcode or gate bounds"); goto done;
        }
        if (stop - start > max_factors) max_factors = stop - start;
        if (op == 2) {
            if (stop - start != 1 || outcomes.data[i] != events) {
                PyErr_SetString(PyExc_ValueError, "non-fresh HMR event"); goto done;
            }
            events++;
        } else if (op == 3) {
            if (outcomes.data[i] >= events) {
                PyErr_SetString(PyExc_ValueError, "uninitialized HMR feedback"); goto done;
            }
        } else if (outcomes.data[i] != UINT32_MAX) {
            PyErr_SetString(PyExc_ValueError, "outcome on an unconditional operation"); goto done;
        }
        if (op == 0) {
            uint32_t target = indices.data[stop - 1];
            for (uint32_t j = start; j + 1 < stop; j++) {
                if (indices.data[j] == target) {
                    PyErr_SetString(PyExc_ValueError, "MCX target is also a control"); goto done;
                }
            }
        }
    }
    capacity = events;
    coefficients = malloc((size_t)(capacity ? capacity : 1) * sizeof(uint32_t));
    order = malloc((size_t)(max_factors ? max_factors : 1) * sizeof(uint32_t));
    if (coefficients == NULL || order == NULL) { PyErr_NoMemory(); goto done; }
    if (coeff.size) memcpy(coefficients, coeff.data, (size_t)coeff.size * sizeof(uint32_t));
    events = coeff.size;
    m->busy = 1;
    Py_BEGIN_ALLOW_THREADS
    for (Py_ssize_t i = 0; i < ops.size && status == 0; i++) {
        uint32_t op = ops.data[i], start = offsets.data[i], stop = offsets.data[i + 1];
        uint32_t value = 0, factor = 1, target = indices.data[stop - 1];
        if (check_time(m) < 0) { status = -1; break; }
        if (op == 2) {
            value = state.data[target];
            coefficients[events++] = value;
            state.data[target] = 0;
        } else {
            uint32_t count = stop - start - (op == 0 ? 1 : 0);
            if (count) {
                products++;
                status = hmr_product(m, state.data, indices.data + start, count, order, &factor);
                if (status < 0) break;
            }
            uint32_t prior = op == 0 ? state.data[target] :
                op == 1 ? phase : coefficients[outcomes.data[i]];
            status = xor_rec(m, prior, factor, &value);
            if (status == 0) status = check_terms(m, factor);
            if (status == 0) status = check_terms(m, value);
            if (status < 0) break;
            if (op == 0) state.data[target] = value;
            else if (op == 1) phase = value;
            else coefficients[outcomes.data[i]] = value;
        }
        if (m->terms[value] > peak) peak = m->terms[value];
    }
    Py_END_ALLOW_THREADS
    m->busy = 0;
    if (status < 0) { handle_manager_error(m); goto done; }
    if (check_time_now(m) < 0) goto done;
    out_state = PyList_New(state.size);
    out_coeff = PyList_New(events);
    if (out_state == NULL || out_coeff == NULL) goto done;
    for (Py_ssize_t i = 0; i < state.size; i++) {
        PyObject *value = PyLong_FromUnsignedLong(state.data[i]);
        if (value == NULL) goto done;
        PyList_SET_ITEM(out_state, i, value);
    }
    for (Py_ssize_t i = 0; i < events; i++) {
        PyObject *value = PyLong_FromUnsignedLong(coefficients[i]);
        if (value == NULL) goto done;
        PyList_SET_ITEM(out_coeff, i, value);
    }
    out_phase = PyLong_FromUnsignedLong(phase);
    out_peak = peak < 0 ? Py_NewRef(Py_None) : PyLong_FromLongLong(peak);
    out_products = PyLong_FromUnsignedLongLong(products);
    if (out_phase && out_peak && out_products)
        result = PyTuple_Pack(5, out_state, out_phase, out_coeff, out_peak, out_products);
done:
    free(state.data); free(coeff.data); free(ops.data); free(indices.data);
    free(offsets.data); free(outcomes.data); free(coefficients); free(order);
    Py_XDECREF(out_state); Py_XDECREF(out_coeff); Py_XDECREF(out_phase);
    Py_XDECREF(out_peak); Py_XDECREF(out_products);
    return result;
}

static PyObject *manager_memory_info(Manager *m, PyObject *unused)
{
    unsigned long long nodes, table, cache, terms, minimum, order, total;
    (void)unused;
    if (check_idle(m) < 0) return NULL;
    nodes = (unsigned long long)m->capacity * sizeof(Node);
    table = (unsigned long long)m->hash_capacity * sizeof(uint32_t);
    cache = (unsigned long long)m->cache_capacity * sizeof(CacheEntry);
    terms = (unsigned long long)m->capacity * sizeof(int64_t);
    minimum = (unsigned long long)m->min_capacity *
        (sizeof(uint32_t) + sizeof(uint64_t) * (m->width > 64 ? 2 : 1));
    order = (unsigned long long)m->width * (sizeof(int32_t) + sizeof(uint32_t));
    total = sizeof(Manager) + nodes + table + cache + terms + minimum + order;
    return Py_BuildValue("{s:K,s:K,s:K,s:K,s:K,s:K,s:K,s:K}",
        "manager_bytes", total, "nodes_bytes", nodes, "unique_bytes", table,
        "cache_bytes", cache, "terms_bytes", terms, "minimum_bytes", minimum,
        "order_bytes", order, "node_capacity", (unsigned long long)m->capacity);
}

static int transfer_rec(Manager *source, Manager *target, uint32_t node,
                        uint32_t *memo, uint32_t *out)
{
    uint32_t lo, hi;
    Node original;
    if (node < 2) { *out = node; return 0; }
    if (memo[node] != NODE_NONE) { *out = memo[node]; return 0; }
    if (tick(target) < 0) return -1;
    original = source->nodes[node];
    if (transfer_rec(source, target, original.lo, memo, &lo) < 0
        || transfer_rec(source, target, original.hi, memo, &hi) < 0
        || mk(target, original.level, lo, hi, out) < 0) return -1;
    memo[node] = *out;
    return 0;
}

static PyObject *manager_clone_roots(Manager *m, PyObject *arg)
{
    U32Array roots = {NULL, 0};
    PyObject *order = NULL, *args = NULL, *kwargs = NULL, *result = NULL, *values = NULL;
    Manager *fresh = NULL;
    uint32_t *memo = NULL, *outputs = NULL;
    int status = 0;
    if (check_idle(m) < 0 || check_time_now(m) < 0
        || u32_from_object(&roots, arg, "roots must be a sequence of node ids") < 0)
        goto done;
    if (check_idle(m) < 0) goto done;
    for (Py_ssize_t i = 0; i < roots.size; i++) {
        if (roots.data[i] >= m->count) {
            PyErr_SetString(PyExc_ValueError, "node id outside this manager"); goto done;
        }
    }
    order = PyList_New(m->width);
    if (order == NULL) goto done;
    for (uint32_t i = 0; i < m->width; i++) {
        PyObject *value = PyLong_FromUnsignedLong(m->order[i]);
        if (value == NULL) goto done;
        PyList_SET_ITEM(order, i, value);
    }
    args = Py_BuildValue("(i)", m->width);
    kwargs = Py_BuildValue("{s:O,s:L,s:L,s:L,s:L}", "order", order,
        "max_nodes", (long long)m->max_nodes, "max_terms", (long long)m->max_terms,
        "cache_limit", (long long)(m->cache_lossy ? m->cache_wanted : 0),
        "max_bytes", (long long)m->max_bytes);
    if (args == NULL || kwargs == NULL) goto done;
    fresh = (Manager *)PyObject_Call((PyObject *)&NativeZDDManagerType, args, kwargs);
    if (fresh == NULL) goto done;
    fresh->started = m->started;
    fresh->deadline = m->deadline;
    fresh->budget_seconds = m->budget_seconds;
    memo = malloc((size_t)m->count * sizeof(uint32_t));
    outputs = malloc((size_t)(roots.size ? roots.size : 1) * sizeof(uint32_t));
    if (memo == NULL || outputs == NULL) { PyErr_NoMemory(); goto done; }
    memset(memo, 0xFF, (size_t)m->count * sizeof(uint32_t));
    m->busy = fresh->busy = 1;
    Py_BEGIN_ALLOW_THREADS
    for (Py_ssize_t i = 0; i < roots.size && status == 0; i++)
        status = transfer_rec(m, fresh, roots.data[i], memo, &outputs[i]);
    Py_END_ALLOW_THREADS
    m->busy = fresh->busy = 0;
    if (status < 0) { handle_manager_error(fresh); goto done; }
    if (check_time_now(fresh) < 0) goto done;
    values = PyList_New(roots.size);
    if (values == NULL) goto done;
    for (Py_ssize_t i = 0; i < roots.size; i++) {
        PyObject *value = PyLong_FromUnsignedLong(outputs[i]);
        if (value == NULL) goto done;
        PyList_SET_ITEM(values, i, value);
    }
    result = PyTuple_Pack(2, fresh, values);
done:
    free(roots.data); free(memo); free(outputs);
    Py_XDECREF(order); Py_XDECREF(args); Py_XDECREF(kwargs);
    Py_XDECREF(fresh); Py_XDECREF(values);
    return result;
}

static PyObject *manager_bind_budget(Manager *m, PyObject *args)
{
    double deadline, started, seconds, python_now, shift;
    long long nodes, terms, bytes = 0;
    PyObject *module, *value;
    if (check_idle(m) < 0 || !PyArg_ParseTuple(args, "dddLL|L:bind_budget",
            &deadline, &started, &seconds, &nodes, &terms, &bytes)) return NULL;
    if (deadline < 0 || started < 0 || seconds < 0 || nodes < 0 || terms < 0 || bytes < 0) {
        PyErr_SetString(PyExc_ValueError, "budget values must be nonnegative"); return NULL;
    }
    module = PyImport_ImportModule("time");
    if (module == NULL) return NULL;
    value = PyObject_CallMethod(module, "perf_counter", NULL);
    Py_DECREF(module);
    if (value == NULL) return NULL;
    python_now = PyFloat_AsDouble(value);
    Py_DECREF(value);
    if (PyErr_Occurred() || check_idle(m) < 0) return NULL;
    shift = get_c_time() - python_now;
    /* All-or-nothing: a refused budget leaves the manager bound to its previous one. */
    if (bytes > 0 && manager_bytes(m) > (uint64_t)bytes) {
        uint64_t used = manager_bytes(m);
        raise_limit_counts("bytes", bytes,
                           used > (uint64_t)INT64_MAX ? INT64_MAX : (int64_t)used, 0);
        return NULL;
    }
    {
        double old_started = m->started, old_deadline = m->deadline;
        double old_seconds = m->budget_seconds;
        int64_t old_nodes = m->max_nodes, old_terms = m->max_terms, old_bytes = m->max_bytes;

        m->started = started + shift;
        m->deadline = deadline > 0 ? deadline + shift : 0;
        m->budget_seconds = seconds;
        m->max_nodes = nodes;
        m->max_terms = terms;
        m->max_bytes = bytes;
        if (check_time_now(m) < 0) {
            m->started = old_started;
            m->deadline = old_deadline;
            m->budget_seconds = old_seconds;
            m->max_nodes = old_nodes;
            m->max_terms = old_terms;
            m->max_bytes = old_bytes;
            return NULL;
        }
    }
    Py_RETURN_NONE;
}

static PyMethodDef manager_methods[] = {
    {"variable", (PyCFunction)manager_variable, METH_O, "Node id of a variable."},
    {"xor", (PyCFunction)manager_xor, METH_VARARGS, "XOR of two node ids."},
    {"product", (PyCFunction)manager_product, METH_VARARGS, "Boolean-ring product of two nodes."},
    {"simulate", (PyCFunction)manager_simulate, METH_VARARGS,
     "Apply a batch of controlled-X gates to a state; returns the new state."},
    {"simulate_hmr", (PyCFunction)manager_simulate_hmr, METH_VARARGS,
     "Apply strict sign/HMR opcodes to physical wires and affine event coefficients."},
    {"terms", (PyCFunction)manager_terms, METH_O, "Number of monomials."},
    {"anf", (PyCFunction)manager_anf, METH_O, "Frozenset of monomial masks."},
    {"from_terms", (PyCFunction)manager_from_terms, METH_O, "Build from distinct masks."},
    {"min_monomial", (PyCFunction)manager_min_monomial, METH_O,
     "Minimum-degree monomial mask, or None for zero."},
    {"size", (PyCFunction)manager_size, METH_O, "Number of reachable internal nodes."},
    {"rename", (PyCFunction)manager_rename, METH_VARARGS,
     "Exact variable renaming: every variable i is moved to level map[i]."},
    {"rename_many", (PyCFunction)manager_rename_many, METH_VARARGS,
     "Rename a batch with a shared memo and per-root admissibility checks."},
    {"clone_roots", (PyCFunction)manager_clone_roots, METH_O,
     "Copy the live DAG to a fresh manager; return (manager, remapped roots)."},
    {"memory_info", (PyCFunction)manager_memory_info, METH_NOARGS,
     "Allocated manager arrays in bytes; excludes allocator overhead and temporary buffers."},
    {"bind_budget", (PyCFunction)manager_bind_budget, METH_VARARGS,
     "Bind a verification's deadline and resource limits without invalidating roots."},
    {"reachable_union", (PyCFunction)manager_reachable_union, METH_VARARGS,
     "Live-node count: size of the union of the DAGs reachable from the roots."},
    {"node_count", (PyCFunction)manager_node_count, METH_NOARGS, "Internal nodes in the table."},
    {"cache_info", (PyCFunction)manager_cache_info, METH_NOARGS,
     "Operation cache mode, capacity and miss count."},
    {NULL, NULL, 0, NULL},
};

static PyTypeObject NativeZDDManagerType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "symq.backends._zdd.NativeZDDManager",
    .tp_basicsize = sizeof(Manager),
    .tp_dealloc = manager_dealloc,
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_doc = "Exact monomial ZDD manager (native core of the zdd backends).",
    .tp_methods = manager_methods,
    .tp_new = manager_new,
};

#ifdef SYMQ_FAULT_INJECT
static PyObject *module_fault_inject(PyObject *self, PyObject *args)
{
    long at;
    int sticky = 0;

    (void)self;
    if (!PyArg_ParseTuple(args, "l|p:_fault_inject", &at, &sticky)) {
        return NULL;
    }
    atomic_store(&symq_fault_sticky, sticky);
    atomic_store(&symq_fault_at, at < 0 ? -1 : at);
    atomic_store(&symq_fault_calls, 0);
    Py_RETURN_NONE;
}

static PyObject *module_fault_calls(PyObject *self, PyObject *ignored)
{
    (void)self;
    (void)ignored;
    return PyLong_FromLong(atomic_load(&symq_fault_calls));
}

static PyObject *module_fault_sites(PyObject *self, PyObject *ignored)
{
    PyObject *sites = PyDict_New();
    int line;

    (void)self;
    (void)ignored;
    if (sites == NULL) {
        return NULL;
    }
    for (line = 0; line < SYMQ_FAULT_LINES; line++) {
        long calls = atomic_load(&symq_site_calls[line]);
        PyObject *key, *value;
        int status;

        if (calls == 0) {
            continue;
        }
        key = PyLong_FromLong(line);
        value = Py_BuildValue("(ll)", calls, atomic_load(&symq_site_failures[line]));
        status = (key == NULL || value == NULL) ? -1 : PyDict_SetItem(sites, key, value);
        Py_XDECREF(key);
        Py_XDECREF(value);
        if (status < 0) {
            Py_DECREF(sites);
            return NULL;
        }
    }
    return sites;
}

static PyMethodDef module_methods[] = {
    {"_fault_sites", module_fault_sites, METH_NOARGS,
     "{source line: (calls, injected failures)} for every allocation site reached so far."},
    {"_fault_inject", module_fault_inject, METH_VARARGS,
     "_fault_inject(at, sticky=False): restart the allocation count and make allocation number "
     "``at`` of this module fail (and every later one when sticky); a negative ``at`` disarms."},
    {"_fault_calls", module_fault_calls, METH_NOARGS,
     "Allocations requested by this module since the last _fault_inject call."},
    {NULL, NULL, 0, NULL},
};
#endif

static struct PyModuleDef zdd_module = {
    PyModuleDef_HEAD_INIT,
    .m_name = "symq.backends._zdd",
    .m_doc = "Native monomial ZDD used by symq.backends.zdd_native.",
    .m_size = -1,
#ifdef SYMQ_FAULT_INJECT
    .m_methods = module_methods,
#endif
};

PyMODINIT_FUNC PyInit__zdd(void)
{
    PyObject *module;

    if (PyType_Ready(&NativeZDDManagerType) < 0) {
        return NULL;
    }
    module = PyModule_Create(&zdd_module);
    if (module == NULL) {
        return NULL;
    }
    Py_INCREF(&NativeZDDManagerType);
    if (PyModule_AddObject(module, "NativeZDDManager", (PyObject *)&NativeZDDManagerType) < 0) {
        Py_DECREF(&NativeZDDManagerType);
        Py_DECREF(module);
        return NULL;
    }
    /* Bump whenever a method's Python-visible signature or return shape changes. */
    if (PyModule_AddIntConstant(module, "ABI_VERSION", 6) < 0) {
        Py_DECREF(module);
        return NULL;
    }
    return module;
}
