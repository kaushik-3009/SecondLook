# Label these comments

Mark exactly one box per item: is the comment a real issue a maintainer would want fixed?

<!-- key: js-validator-js-ee33432|src/lib/isCreditCard.js|21|2fc995db -->
```

==============================================================================
js-validator-js-ee33432 [clean] validatorjs/validator.js  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): feat(isCreditCard): enhancements (#2008)
--- comment @ src/lib/isCreditCard.js:26  [plausible/medium]
`in` operator checks inherited prototype properties, causing TypeError for providers like 'constructor' or 'toString'
`provider.toLowerCase() in cards` is true for inherited properties of Object.prototype (e.g. 'constructor', 'toString', 'valueOf'). For such a provider, line 23 does `cards[provider.toLowerCase()].test(sanitized)` — since that value is not a RegExp (e.g. Object.prototype.constructor), calling .test throws a TypeError (or worse, calls an arbitrary inherited function).
Scenario: isCreditCard('375556917985515', { provider: 'toString' }): `in` returns true, then `cards['toString'].test(...)` throws `TypeError: cards[...].test is not a function`. Expected: throw the 'not a valid credit card provider' Error (or return false).
--- diff excerpt
      -   assertString(str);
      -   const sanitized = str.replace(/[- ]+/g, '');
      -   if (!creditCard.test(sanitized)) {
   17 + export default function isCreditCard(card, options = {}) {
   18 +   assertString(card);
   19 +   const { provider } = options;
   20 +   const sanitized = card.replace(/[- ]+/g, '');
   21 +   if (provider && provider.toLowerCase() in cards) {
   22 +     // specific provider in the list
   23 +     if (!(cards[provider.toLowerCase()].test(sanitized))) {
   24 +       return false;
   25 +     }
   26 +   } else if (provider && !(provider.toLowerCase() in cards)) {
   27 +     /* specific provider not in the list */
   28 +     throw new Error(`${provider} is not a valid credit card provider.`);
   29 +   } else if (!(allCards.test(sanitized))) {
   30 +     // no specific provider
   31       return false;
   32     }
      -   return isLuhnValid(str);
   33 +   return isLuhnValid(card);
   34   }

```
- [ ] real
- [x] not real
Reason: isCreditCard lowercases the provider before `in cards`, so 'toString'/'valueOf' never match an inherited key; only 'constructor'/'__proto__' would, and those still just throw (TypeError instead of the custom Error) for a nonsensical provider string, so not a realistic defect.

<!-- key: py-dateutil-e95ce14|dateutil/tz/_common.py|90|fbd86e42 -->
```

==============================================================================
py-dateutil-e95ce14 [clean] dateutil/dateutil  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Improve fold backport compatibility.
--- comment @ dateutil/tz/_common.py:92  [confirmed/high]
replace(fold=0) passes the `fold` keyword to the plain `datetime` constructor, raising TypeError on Python < 3.6
This class exists specifically to provide PEP 495 support on Python versions before 3.6. When a caller passes `fold=0`, `dt_class` becomes the plain `datetime` class, but the `fold` key is left in `kwargs` and passed to `datetime(**kwargs)`. On Python < 3.6 the `datetime` constructor does not accept a `fold` keyword, so `d.replace(fold=0)` raises `TypeError: 'fold' is an invalid keyword argument`, instead of returning a naive/plain datetime with fold=0. The `fold` key should be removed from kwargs when the plain `datetime` class is selected (i.e. when its value is falsy and the target class is pre-3.6 `datetime`).
Scenario: On Python < 3.6 (or the pypy3 build this fix targets): `d = _DatetimeWithFold(2015, 11, 1, 1, 30, tzinfo=tzutc())`; call `d.replace(fold=0)`. Expected: a `datetime.datetime` with the same fields. Actual: `TypeError: 'fold' is an invalid keyword argument for this function`.
--- diff excerpt
   80 +             for arg, argname in zip(args, argnames):
   81 +                 if argname in kwargs:
   82 +                     raise TypeError('Duplicate argument: {}'.format(argname))
   83 + 
   84 +                 kwargs[argname] = arg
   85 + 
   86 +             for argname in argnames:
   87 +                 if argname not in kwargs:
   88 +                     kwargs[argname] = getattr(self, argname)
   89 + 
   90 +             dt_class = self.__class__ if kwargs.get('fold', 1) else datetime
   91 + 
   92 +             return dt_class(**kwargs)
   93 + 
   94           @property
   95           def fold(self):
   96               return 1

```
- [x] real
- [ ] not real
Reason: In the pre-3.6 `_DatetimeWithFold.replace` (dateutil/tz/_common.py:90-92) the `fold` key is never popped from kwargs, so `replace(fold=0)` calls `datetime(..., fold=0)` (and fold=1 calls the subclass, which inherits datetime.__new__), raising TypeError on Python < 3.6; the `kwargs.get('fold', 1)` branch is effectively dead.

<!-- key: py-loguru-fa51724|loguru/_logger.py|79|3d43f0c4 -->
```

==============================================================================
py-loguru-fa51724 [clean] Delgan/loguru  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Make handlers and levels class attributes
--- comment @ loguru/_logger.py:79  [confirmed/medium]
bind() no longer shares `catch` and now constructs a full Logger, coupling it to global class state
The old implementation deliberately created a lightweight wrapper sharing `self.catch` (and the counter) with the parent, so the Catcher behaved identically on the bound logger. Now `bind()` calls `Logger()`, which builds a *new* `Catcher(self)` bound to the new instance. Any behavior tied to Catcher identity (e.g. `logger.catch` used as a decorator whose wrapped function is later called through a different logger reference) or future Catcher state is silently divergent between parent and bound logger. More importantly, `Logger()` pulls in the class-level `_handlers`/`_levels` (see the isolation issue), so `bind()` result is a full-weight logger coupled to global state instead of the intended reference-sharing described in the removed comment.
Scenario: logger.catch decorated function stored, then parent logger state mutated: with the new code the bound logger's Catcher references a different object; combined with class-level `_handlers`, `logger.bind().stop()` removes the parent's sinks too.
--- diff excerpt
   73 +     _levels = _default_levels.copy()
   74 + 
   75       def __init__(self):
      -         self._handlers_count = itertools.count()
      -         self._handlers = {}
      -         self._levels = {}
   76           self.catch = Catcher(self)
   77           self.extra = {}
   78   
      -         self._init_levels()
      -         atexit.register(self.stop)
      - 
   79       def bind(self, **kwargs):
      -         # For performance reasons, it does not return an actual wrapper
      -         # But user does not have to know implementation details
      -         # The key is that each attribute have to be a reference, so loggers share same handlers and levels
      -         logger = Logger.__new__(Logger)
      -         logger._handlers_count = self._handlers_count
      -         logger._handlers = self._handlers
      -         logger._levels = self._levels
      -         logger.catch = self.catch
   80 +         logger = Logger()
   81           logger.extra = {**self.extra, **kwargs}
   82           return logger

```
- [ ] real
- [x] not real
Reason: Handlers, levels and the counter are now class attributes (loguru/_logger.py:71-73), so `Logger()` in bind() shares them by design exactly as the old reference-copying did (`bind().stop()` already cleared the shared handlers before); a per-instance Catcher bound to the bound logger is intended, not a defect.

<!-- key: py-click-dd39a03|click/_termui_impl.py|163|50a35c8c -->
```

==============================================================================
py-click-dd39a03 [clean] pallets/click  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Added support for current item display to progressbar.
--- comment @ click/_termui_impl.py:163  [confirmed/medium]
Position display silently disabled for unknown-length progress bars
Previously, when the length was unknown, `show_pos` defaulted to `None` and `format_progress_line` resolved it to `True`, so unknown-length bars always showed the position. The PR removes that resolution and changes the `progressbar` default to `show_pos=False`, so an unknown-length progress bar that previously displayed '0/…' style position info now shows nothing. Any existing caller passing no `show_pos` with an unknown-length iterable loses the position display with no way to recover the old behavior except passing `show_pos=True` explicitly. This is a silent behavior change to the public API rather than a documented replacement (the docstring only says the default is now `False`, breaking the old contract stated in the prior docstring).
Scenario: Call `click.progressbar(iterable)` where `iterable` is a generator (no length), on a tty, with no `show_pos` argument, and iterate. Old code rendered the bar including the position counter in the info section; new code renders the bar with the info section missing the position. If back-compat is desired, the resolution `if show_pos is None: show_pos = not self.length_known` should be kept in `format_progress_line`.
--- diff excerpt
  152 +                 show_percent = not self.show_pos
  153           else:
  154               if self.finished:
  155                   bar = self.fill_char * self.width
@@ -158,15 +159,17 @@ def format_progress_line(self):
  159                       bar[int((math.cos(self.pos * self.time_per_iteration)
  160                           / 2.0 + 0.5) * self.width)] = self.fill_char
  161                   bar = ''.join(bar)
      -             if show_pos is None:
      -                 show_pos = True
  162   
      -         if show_pos:
  163 +         if self.show_pos:
  164               info_bits.append(self.format_pos())
  165           if show_percent:
  166               info_bits.append(self.format_pct())
  167           if self.show_eta and self.eta_known and not self.finished:
  168               info_bits.append(self.format_eta())
  169 +         if self.item_show_func is not None:
  170 +             item_info = self.item_show_func(self.current_item)
  171 +             if item_info is not None:
  172 +                 info_bits.append(item_info)
  173   
  174           return (self.bar_template % {

```
- [ ] real
- [x] not real
Reason: The default change is deliberate and documented: termui.progressbar now defaults `show_pos=False` and its docstring was explicitly rewritten to 'The default is `False`' (click/termui.py:227-228); not an accidental regression.

<!-- key: py-attrs-024a16c|src/attr/_make.py|125|832759a5 -->
```

==============================================================================
py-attrs-024a16c [clean] python-attrs/attrs  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Feature/fields properties (#88)
--- comment @ src/attr/_make.py:128  [confirmed/medium]
Attribute named `count` or `index` shadows tuple methods on `__attrs_attrs__`
The generated tuple subclass adds a property for every attribute name. If an attrs class has an attribute named `count` or `index`, the property overrides the inherited `tuple.count`/`tuple.index` methods, so `attr.fields(C).count` returns an `Attribute` instead of a bound method. e.g. `attr.make_class("C", ["count"])`; `fields(C).count` should be the tuple method `<built-in method count>` but is now the `x`-like property, breaking any caller (including attrs internals or user code) that relies on tuple methods of `__attrs_attrs__`.
Scenario: Define `@attr.s class C: count = attr.ib()`. `attr.fields(C).count` now evaluates to the Attribute (property via itemgetter) rather than the inherited tuple.count method. Any code doing `fields(C).count(x)` raises TypeError. Should not shadow tuple API.
--- diff excerpt
  116 +     The subclass is a bare tuple with properties for names.
  117 + 
  118 +     class MyClassAttributes(tuple):
  119 +         x = property(itemgetter(0))
  120 +     """
  121 +     attr_class_name = "{}Attributes".format(cls_name)
  122 +     attr_class_template = ["class {}(tuple):".format(attr_class_name)]
  123 +     if attr_names:
  124 +         for i, attr_name in enumerate(attr_names):
  125 +             attr_class_template.append(_tuple_property_pat.format(
  126 +                 index=i,
  127 +                 attr_name=attr_name,
  128 +             ))
  129 +     else:
  130 +         attr_class_template.append("    pass")
  131 +     globs = {'itemgetter': itemgetter}
  132 +     eval(compile("\n".join(attr_class_template), '', 'exec'), globs)
  133 +     return globs[attr_class_name]
  134 + 
  135 + 
  136   def _transform_attrs(cls, these):
  137       """
  138       Transforms all `_CountingAttr`s on a class into `Attribute`s and saves the
      -     list as a tuple in `__attrs_attrs__`.

```
- [ ] real
- [x] not real
Reason: Properties named after attributes on the generated tuple subclass are the intended namedtuple-like design of `fields(C)`; attrs itself never calls `.count`/`.index` on `__attrs_attrs__` (grep of src/attr), so shadowing only affects an odd user pattern.

<!-- key: py-marshmallow-9d82f9c|marshmallow/fields.py|161|99dc39bd -->
```

==============================================================================
py-marshmallow-9d82f9c [clean] marshmallow-code/marshmallow  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Allow accessor function to be configured
--- comment @ marshmallow/fields.py:164  [plausible/medium]
accessor is dropped when serializing collections (many=True)
Marshaller.serialize recursively calls itself for each item in a collection but does not forward the new `accessor` argument, so `many=True` schemas with a custom accessor fall back to the default `utils.get_value` for every element. For a dict-based schema with `many=True`, values are looked up via `utils.get_value` on dicts (which happens to work) — but any accessor whose signature/semantics differ from `utils.get_value` silently stops being used, producing wrong/missing data with no error.
Scenario: Define `Schema(many=True)` with `Meta: accessor = my_accessor` where `my_accessor` reads from a wrapper object differently than `utils.get_value` (e.g. `lambda key, obj: obj.data.get(key)`). `schema.dump([wrapper1, wrapper2])` returns None/missing values for every field because the accessor isn't propagated to the recursive call at line 161.
--- diff excerpt
  144           """Takes raw data (a dict, list, or other object) and a dict of
  145           fields to output and serializes the data based on those fields.
  146   
@@ -150,6 +151,7 @@ def serialize(self, obj, fields_dict, many=False, strict=False, skip_missing=Fal
  151           :param bool strict: If `True`, raise errors if invalid data are passed in
  152               instead of failing silently and storing the errors.
  153           :param skip_missing: If `True`, skip key:value pairs when ``value`` is `None`.
  154 +         :param callable accessor: Function to use for getting values from ``obj``.
  155           :return: An `OrderedDict` of the marshalled data
  156   
  157           .. versionchanged:: 1.0.0
@@ -162,7 +164,7 @@ def serialize(self, obj, fields_dict, many=False, strict=False, skip_missing=Fal
  164           for attr_name, field_obj in iteritems(fields_dict):
  165               key = ''.join([self.prefix, attr_name])
  166               value = _call_and_store(
      -                 getter_func=partial(field_obj.serialize, attr_name),
  167 +                 getter_func=partial(field_obj.serialize, attr_name, accessor=accessor),
  168                   data=obj,
  169                   field_name=key,
  170                   field_obj=field_obj,
@@ -322,13 +324,14 @@ def __repr__(self):
  324                   'validate={self.validate}, required={self.required})>'
  325                   .format(ClassName=self.__class__.__name__, self=self))
  326   

```
- [x] real
- [ ] not real
Reason: At the PR head `Marshaller.serialize` (marshmallow/fields.py:160-162) recurses for many=True as `self.serialize(d, fields_dict, many=False, strict=strict)` without `accessor` (or skip_missing), so a Schema's custom `Meta.accessor` set in schema.py:228/411 is silently ignored for collection dumps.

<!-- key: py-attrs-024a16c|src/attr/_make.py|132|492b6c07 -->
```

==============================================================================
py-attrs-024a16c [clean] python-attrs/attrs  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Feature/fields properties (#88)
--- comment @ src/attr/_make.py:132  [plausible/medium]
`eval` of class body breaks when class name is not a valid identifier
`attrs.make_class` accepts arbitrary name strings via `type(name, ...)` (e.g. `"my-class"` or names with dots for programmatic class creation). The generated source `"class my-classAttributes(tuple):"` is a SyntaxError when compiled at line 132, so class creation crashes with SyntaxError instead of working.
Scenario: `attr.make_class("my-class", ["x"])` previously worked (type() accepts any string); now `_transform_attrs` → `_make_attr_tuple_class` raises `SyntaxError: invalid syntax` while compiling the template.
--- diff excerpt
  120 +     """
  121 +     attr_class_name = "{}Attributes".format(cls_name)
  122 +     attr_class_template = ["class {}(tuple):".format(attr_class_name)]
  123 +     if attr_names:
  124 +         for i, attr_name in enumerate(attr_names):
  125 +             attr_class_template.append(_tuple_property_pat.format(
  126 +                 index=i,
  127 +                 attr_name=attr_name,
  128 +             ))
  129 +     else:
  130 +         attr_class_template.append("    pass")
  131 +     globs = {'itemgetter': itemgetter}
  132 +     eval(compile("\n".join(attr_class_template), '', 'exec'), globs)
  133 +     return globs[attr_class_name]
  134 + 
  135 + 
  136   def _transform_attrs(cls, these):
  137       """
  138       Transforms all `_CountingAttr`s on a class into `Attribute`s and saves the
      -     list as a tuple in `__attrs_attrs__`.
  139 +     list as a namedtuple in `__attrs_attrs__`.
  140   
  141       If *these* is passed, use that and don't look for them on the class.
  142       """

```
- [ ] real
- [x] not real
Reason: Class names passed to make_class are in practice identifiers; non-identifier names like 'my-class' are an unrealistic input (the same eval approach remains in upstream attrs), so this is not a defect worth fixing.

<!-- key: py-marshmallow-9b5e0c1|marshmallow/fields.py|214|c41a48f4 -->
```

==============================================================================
py-marshmallow-9b5e0c1 [clean] marshmallow-code/marshmallow  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Add preprocess parameter to Unmarshaller
--- comment @ marshmallow/fields.py:211  [plausible/medium]
many=True drops preprocess (and postprocess/validators), so they are silently never applied
The new `preprocess` parameter is only honored on the non-`many` code path. When `deserialize` is called with `many=True`, line 214 recurses into `self.deserialize(d, fields_dict, many=False)` without forwarding `preprocess`, `postprocess`, `validators`, or `strict`, so the early `return` bypasses all of them. A user who supplies a preprocessor with a collection gets silently wrong results (the preprocessor never runs). Same latent issue exists for postprocess, but `preprocess` is the feature this PR adds and it is broken for `many=True` from day one.
Scenario: Call `unmarshal.deserialize([{'a': 10}], fields_dict, many=True, preprocess=[preprocessor])` with the same `fields_dict`/`preprocessor` as the new test. Current behavior: the preprocessor is never invoked and the result is `[OrderedDict([('a', 10)])]`. Expected: `OrderedDict([('a', 11)])` inside the list.
--- diff excerpt
  200   
  201           :param dict data: The data to deserialize.
  202           :param dict fields_dict: Mapping of field names to :class:`Field` objects.
  203           :param bool many: Set to ``True`` if ``data`` should be deserialized as
  204               a collection.
      -         :param callable postprocess: Post-processing function that is passed the
  205 +         :param list validators: List of validation functions to apply to the
  206               deserialized dictionary.
  207 +         :param list preprocess: List of pre-processing functions.
  208 +         :param list postprocess: List of post-processing functions.
  209           :param bool strict: If ``True``, raise errors if invalid data are passed in
  210               instead of failing silently and storing the errors.
  211           :return: An OrderedDict of the deserialized data.
@@ -230,11 +232,18 @@ def deserialize(self, data, fields_dict, many=False, validators=None,
  232               if raw_value is not missing:
  233                   items.append((key, value))
  234           ret = OrderedDict(items)
  235 + 
  236 +         if preprocess:
  237 +             preprocess = preprocess or []
  238 +             for func in preprocess:
  239 +                 ret = func(ret)
  240           if validators:
  241               validators = validators or []

```
- [x] real
- [ ] not real
Reason: `Unmarshaller.deserialize` (marshmallow/fields.py:213-214) returns `[self.deserialize(d, fields_dict, many=False) for d in data]`, dropping preprocess/validators/postprocess/strict, so the new preprocess hook (and Schema.load's make_object/validators) never run for many=True.

<!-- key: py-toolz-b8ea660|toolz/dicttoolz/core.py|161|21604f46 -->
```

==============================================================================
py-toolz-b8ea660 [clean] pytoolz/toolz  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Added get-in function
--- comment @ toolz/dicttoolz/core.py:161  [plausible/high]
`reduce` is never imported; `get_in` raises NameError on every call under Python 3
The diff adds `import operator` but uses the builtin `reduce`, which does not exist in Python 3 (it lives in `functools` / `toolz.compatibility`). When `get_in` is called, the name lookup of `reduce` raises `NameError` inside the try block; `NameError` is not in the caught exception tuple, so it propagates and every call fails. The repository already imports `reduce` from `toolz.compatibility` in other modules (e.g. `toolz/functoolz/tests/test_core.py` uses `from toolz.compatibility import reduce`). Failing scenario: `get_in({'a': 1}, ['a'])` returns... raises `NameError: name 'reduce' is not defined`, and the doctest at line 151 (`get_in(transaction, ['purchase', 'items', 0])`) fails. It should return `1` / `'Apple'`.
Scenario: Call `get_in({'name': 'Alice'}, ['name'])` on Python 3: NameError instead of 'Alice'.
--- diff excerpt
  149 +     ...                             'costs': [0.50, 1.25]},
  150 +     ...                'credit card': '5555-1234-1234-1234'}
  151 +     >>> get_in(transaction, ['purchase', 'items', 0])
  152 +     'Apple'
  153 +     >>> get_in(transaction, ['name'])
  154 +     'Alice'
  155 +     >>> get_in(transaction, ['purchase', 'total'])
  156 +     >>> get_in(transaction, ['purchase', 'items', 'apple'])
  157 +     >>> get_in(transaction, ['purchase', 'total'], 0)
  158 +     0
  159 +     """
  160 +     try:
  161 +         return reduce(operator.getitem, keys, d)
  162 +     except (KeyError, IndexError, TypeError) as e:
  163 +         return default

```
- [x] real
- [ ] not real
Reason: toolz/dicttoolz/core.py only imports `operator`; `reduce` is not a builtin on Python 3 (supported per .travis.yml 3.2/3.3) and NameError is not in the caught tuple, so every `get_in` call and its doctests fail on Py3.

<!-- key: py-dateutil-e95ce14|dateutil/tz/_common.py|80|2eac7ed2 -->
```

==============================================================================
py-dateutil-e95ce14 [clean] dateutil/dateutil  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Improve fold backport compatibility.
--- comment @ dateutil/tz/_common.py:80  [plausible/low]
More than 8 positional arguments are silently truncated instead of raising TypeError
`zip(args, argnames)` silently drops any positional arguments beyond the 8 recognized names. The real `datetime.replace` raises `TypeError: ... takes at most N arguments` when given too many positional arguments, so this replacement has divergent error behavior: `d.replace(2015, 1, 1, 0, 0, 0, 0, None, 'extra')` silently ignores `'extra'` and returns a datetime, where stdlib raises a TypeError. Similarly a too-few-args call just fills from self, which matches stdlib, but extra args must error.
Scenario: `d = _DatetimeWithFold(2015, 11, 1, 1, 30)`; call `d.replace(2016, 1, 1, 0, 0, 0, 0, None, 99)`. Expected: `TypeError` about too many arguments. Actual: silently returns `_DatetimeWithFold(2016, 1, 1, 0, 0, 0, 0, None)`, discarding `99`.
--- diff excerpt
   68 +             specified. Note that tzinfo=None can be specified to create a naive
   69 +             datetime from an aware datetime with no conversion of date and time
   70 +             data.
   71 + 
   72 +             This is reimplemented in ``_DatetimeWithFold`` because pypy3 will
   73 +             return a ``datetime.datetime`` even if ``fold`` is unchanged.
   74 +             """
   75 +             argnames = (
   76 +                 'year', 'month', 'day', 'hour', 'minute', 'second',
   77 +                 'microsecond', 'tzinfo'
   78 +             )
   79 + 
   80 +             for arg, argname in zip(args, argnames):
   81 +                 if argname in kwargs:
   82 +                     raise TypeError('Duplicate argument: {}'.format(argname))
   83 + 
   84 +                 kwargs[argname] = arg
   85 + 
   86 +             for argname in argnames:
   87 +                 if argname not in kwargs:
   88 +                     kwargs[argname] = getattr(self, argname)
   89 + 
   90 +             dt_class = self.__class__ if kwargs.get('fold', 1) else datetime
   91 + 

```
- [ ] real
- [x] not real
Reason: Silently ignoring a 9th positional argument to `replace` on a private pre-3.6 backport class is a trivial divergence from stdlib error behaviour that no realistic caller hits.

<!-- key: py-tenacity-4294e97|tenacity/__init__.py|111|379485e2 -->
```

==============================================================================
py-tenacity-4294e97 [clean] jd/tenacity  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Make sure statistics are thread locals
--- comment @ tenacity/__init__.py:111  [plausible/high]
threading.local attribute only exists on the creating thread, breaking Retrying from other threads
The PR moves statistics into a threading.local initialized in __init__ (`self._local.statistics = {}`). Attributes set on a threading.local instance are only visible from the thread that set them. When a Retrying object created in the main thread is used via `.call()` (or `.statistics` is read) from another thread — the very concurrency scenario this change targets — `self._local.statistics` raises `AttributeError` because that thread's local never had `statistics` assigned. Failing scenario: `r = Retrying()` in main thread, then `t = threading.Thread(target=lambda: r.call(f))` — inside the new thread, line 137 `self.statistics.clear()` accesses `self._local.statistics` and raises `AttributeError` before the wrapped function is even called. Previously this worked fine. The fix is to lazily initialize in the accessor (e.g., `try: return self._local.statistics except AttributeError: self._local.statistics = {}; return ...`) or initialize inside `call`.
Scenario: Retrying object created in one thread, call()/statistics accessed from a worker thread raises AttributeError; it should return fresh statistics for that thread.
--- diff excerpt
   18   import sys
   19 + import threading
   20   import time
   21   
   22   from monotonic import monotonic as now
@@ -105,8 +106,9 @@ def __init__(self,
  106           self.retry = retry
  107           self.before = before
  108           self.after = after
      -         self._statistics = {}
  109           self.reraise = reraise
  110 +         self._local = threading.local()
  111 +         self._local.statistics = {}
  112   
  113       def __repr__(self):
  114           attrs = _utils.visible_attrs(self, attrs={'me': id(self)})
@@ -129,15 +131,15 @@ def statistics(self):
  131                        gathered or removed so before accessing keys ensure that
  132                        they actually exist and handle when they do not.
  133           """
      -         return self._statistics
  134 +         return self._local.statistics
  135   
  136       def call(self, fn, *args, **kwargs):

```
- [x] real
- [ ] not real
Reason: `self._local.statistics = {}` (tenacity/__init__.py:110-111) is only set on the constructing thread, and `call()` does `self.statistics.clear()` -> `self._local.statistics`, so a Retrying/@retry created at import and used from a worker thread raises AttributeError.

<!-- key: go-semver-7e1d6d9|constraints.go|172|3f7283a7 -->
```

==============================================================================
go-semver-7e1d6d9 [clean] Masterminds/semver  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Added support for carets.
--- comment @ constraints.go:174  [confirmed/medium]
cvRegex character classes include the literal '|', causing panics on constraints containing single pipes
The character classes `[0-9|x|X|\*]` are written as alternations inside a bracket expression, which in Go regexp means the class matches digits, the letter x/X, star, AND the literal `|` character. So a constraint like "^1|2" is matched by constraintCaretRegex with v[1] = "1|2"; isX is false, ParseInt("1|2") fails, and the code panics on line 218/228/237 instead of returning a parse error. The `|` should not be in the character classes at all.
Scenario: Call NewConstraint("^1|2"). Expected: an invalid-constraint error. Actual: panic("Error converting string to Int. Should not occur.").
--- diff excerpt
   98   }
   99   
  100   // An individual constraint
@@ -163,6 +166,16 @@ func constraintLessThanEqual(v, c *Version) bool {
  166   var constraintRangeRegex *regexp.Regexp
  167   var rewriteFuncs = []rwfunc{
  168   	rewriteRange,
  169 + 	rewriteCarets,
  170 + }
  171 + 
  172 + const cvRegex string = `v?([0-9|x|X|\*]+)(\.[0-9|x|X|\*]+)?(\.[0-9|x|X|\*]+)?` +
  173 + 	`(-([0-9A-Za-z\-]+(\.[0-9A-Za-z\-]+)*))?` +
  174 + 	`(\+([0-9A-Za-z\-]+(\.[0-9A-Za-z\-]+)*))?`
  175 + 
  176 + func isX(x string) bool {
  177 + 	l := strings.ToLower(x)
  178 + 	return l == "x" || l == "*"
  179   }
  180   
  181   func rewriteRange(i string) string {
@@ -178,3 +191,56 @@ func rewriteRange(i string) string {
  191   
  192   	return o
  193   }

```
- [x] real
- [ ] not real
Reason: The bracket classes `[0-9|x|X|\*]` include '|', and rewriteCarets runs before the '||' split; I ran NewConstraint("^1||^2") and NewConstraint("^1|2") at the PR head and both panic with 'Error converting string to Int'.

<!-- key: go-cobra-f81b784|command.go|947|ad3d54ce -->
```

==============================================================================
go-cobra-f81b784 [clean] spf13/cobra  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Make flags declared outside spf13.pflag persistent flags on the parent
--- comment @ command.go:947  [plausible/high]
Injecting pflag.CommandLine flags into root PersistentFlags can later cause a panic when a same-named flag is registered
The new code copies every flag from pflag.CommandLine into the root command's PersistentFlags (as a side effect of merging a subcommand). Since the root command's PersistentFlags are permanent global state of the command tree, this can poison the tree: if the application later registers a persistent flag whose name collides with one of the global flags, pflag's AddFlag panics with "flag redefined". Concrete scenario: a program registers `pflag.Bool("verbose", ...)` on pflag.CommandLine; the first Execute/mergePersistentFlags call injects it into rootCmd.PersistentFlags(); afterwards `rootCmd.PersistentFlags().Bool("verbose", ...)` (or a VarP registration) panics instead of working.
Scenario: 1) `pflag.BoolVar(&v, "verbose", false, "")` on pflag.CommandLine. 2) Create root with a subcommand and call root.Execute() (or otherwise trigger mergePersistentFlags on the subcommand) — global flag lands in root.PersistentFlags(). 3) Call `rootCmd.PersistentFlags().BoolVarP(&b, "verbose", "v", false, "")` — AddFlag panics "verbose flag redefined", crashing the program. Expected: no panic; the merge should not permanently pollute the root's PersistentFlags.
--- diff excerpt
### command.go
@@ -942,6 +942,13 @@ func (c *Command) mergePersistentFlags() {
  942   		c.PersistentFlags().VisitAll(addtolocal)
  943   	}
  944   	rmerge = func(x *Command) {
  945 + 		if ! x.HasParent() {
  946 + 			flag.CommandLine.VisitAll(func(f *flag.Flag) {
  947 + 				if x.PersistentFlags().Lookup(f.Name) == nil {
  948 + 					x.PersistentFlags().AddFlag(f)
  949 + 				}
  950 + 			})
  951 + 		}
  952   		if x.HasPersistentFlags() {
  953   			x.PersistentFlags().VisitAll(func(f *flag.Flag) {
  954   				if c.Flags().Lookup(f.Name) == nil {

```
- [ ] real
- [x] not real
Reason: Merging pflag.CommandLine into the root's PersistentFlags is the intended behaviour of this change (upstream cobra still does it) and it skips names already defined; the panic needs an app to register a colliding persistent flag after Execute, which is not a realistic flow.

<!-- key: go-semver-08bb314|constraints.go|160|0458d5dc -->
```

==============================================================================
go-semver-08bb314 [clean] Masterminds/semver  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Added wildcard support to the = and != functions
--- comment @ constraints.go:160  [plausible/medium]
Major-wildcard constraints ("!=x", "!=*") are not detected, so they pass versions with a non-zero major
The new dirty-branch of constraintNotEqual can detect wildcard minors (via c.minorDirty) but has no way to detect a wildcard major. parseConstraint turns an "x"/"*" major into the value 0, so for a constraint like "!=x" or "!=*" the code compares v.Major() against 0. Failing scenario: NewConstraint("!=x") (or "!=*", which the parser accepts — the existing test uses "~*"), then Check on version 5.1.0: c.con.Major()==0 != 5, so line 161 returns true, i.e. 5.1.0 satisfies "not equal to any version". Expected: since the wildcard major excludes every version, Check should return false for 5.1.0. (Conversely for 0.1.0 it returns false only by coincidence of the zero value.) The constraint should either be rejected or handled with a majorDirty flag like minorDirty.
Scenario: c, _ := NewConstraint("!=x"); v, _ := NewVersion("5.1.0"); c.Check(v) currently returns true; a wildcard major should exclude all versions, so it should return false.
--- diff excerpt
   71   		">":  constraintGreaterThan,
   72   		"<":  constraintLessThan,
@@ -155,11 +155,20 @@ function:   constraintOps[m[1]],
  155   }
  156   
  157   // Constraint functions
      - func constraintEqual(v *Version, c *constraint) bool {
      - 	return v.Equal(c.con)
      - }
      - 
  158   func constraintNotEqual(v *Version, c *constraint) bool {
  159 + 	if c.dirty {
  160 + 		if c.con.Major() != v.Major() {
  161 + 			return true
  162 + 		}
  163 + 		if c.con.Minor() != v.Minor() && !c.minorDirty {
  164 + 			return true
  165 + 		} else if c.minorDirty {
  166 + 			return false
  167 + 		}
  168 + 
  169 + 		return false
  170 + 	}
  171 + 

```
- [ ] real
- [x] not real
Reason: '!=x' / '!=*' (not-equal to every version) is a nonsensical constraint; parseConstraint (constraints.go:126-129) coerces it to dirty 0.0.0 the same way as other ops, and no realistic user relies on it.

<!-- key: js-ejs-f276231|lib/ejs.js|311|fdaed4a7 -->
```

==============================================================================
js-ejs-f276231 [clean] mde/ejs  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): feat(includer): implementing 'includer' function to options
--- comment @ lib/ejs.js:311  [plausible/medium]
When the include file is not found and the includer returns falsy, the error message is broken
With an `includer` function configured, `getIncludePath` no longer throws for a missing relative include (line 182 skips the throw), and `opts.filename` ends up `undefined`. If the includer then returns a falsy value, execution reaches `handleCache(opts)` (line 319) which tries to load a file at `undefined`, producing a cryptic `TypeError: path must be a string` / ENOENT(undefined) instead of the previous, informative `Could not find the include file "..."` error.
Scenario: Set `includer: function() { return null; }` (or an includer that returns falsy for missing files) and render a template containing `<% include does-not-exist.ejs %>`. Expected: an error naming the missing include file. Actual: a TypeError about an invalid path, masking the real problem.
--- diff excerpt
  180         includePath = resolvePaths(path, views);
  181       }
      -     if (!includePath) {
  182 +     if (!includePath && typeof options.includer !== 'function') {
  183         throw new Error('Could not find the include file "' +
  184             options.escapeFunction(path) + '"');
  185       }
@@ -307,6 +307,15 @@ function fileLoader(filePath){
  307   function includeFile(path, options) {
  308     var opts = utils.shallowCopy({}, options);
  309     opts.filename = getIncludePath(path, opts);
  310 +   if (typeof options.includer === 'function') {
  311 +     var includerResult = options.includer(path, opts.filename);
  312 +     if (includerResult) {
  313 +       if (includerResult.filename) {
  314 +         opts.filename = includerResult.filename;
  315 +       }
  316 +       return handleCache(opts, includerResult.template);
  317 +     }
  318 +   }
  319     return handleCache(opts);
  320   }
  321   

```
- [ ] real
- [x] not real
Reason: When the includer returns falsy for a missing include, handleCache(opts) still throws ('Internal EJS error: no file name or template provided', lib/ejs.js:226-229), not the claimed TypeError; the result is only a less informative error message, not wrong behaviour.

<!-- key: py-loguru-1c40a8b|loguru/_recattrs.py|46|605f28c3 -->
```

==============================================================================
py-loguru-1c40a8b [clean] Delgan/loguru  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Refactor record attributes to ease patching (remove str inheritance)
--- comment @ loguru/_recattrs.py:55  [confirmed/medium]
ExceptionRecattr loses tuple equality and repr from namedtuple
ExceptionRecattr was previously a namedtuple, so `record["exception"] == (type, value, tb)` compared equal by value, and it had a useful repr. The new plain class only adds `__getitem__`; equality falls back to identity, so a tuple with the same contents is no longer equal. Any user code (or repo tests) comparing the record's exception to a tuple now gets False.
Scenario: Log `logger.exception(...)` inside a try/except, capture the record in a sink, then evaluate `msg.record["exception"] == (exc_type, exc_value, tb)`. Before the PR this evaluates True (namedtuple __eq__); after it evaluates False because the class does not define __eq__. Similarly `repr(record["exception"])` changes from the namedtuple form to '<loguru._recattrs.ExceptionRecattr object at 0x...>'.
--- diff excerpt
   45   
   46 + class ExceptionRecattr:
   47 +     __slots__ = ("type", "value", "traceback")
   48   
      - class ProcessRecattr(str):
      -     __slots__ = ("name", "id")
   49 +     def __init__(self, type_, value, traceback):
   50 +         self.type = type_
   51 +         self.value = value
   52 +         self.traceback = traceback
   53   
   54 +     def __getitem__(self, index):
   55 +         return (self.type, self.value, self.traceback)[index]
   56   
      - class ExceptionRecattr(namedtuple("ExceptionRecattr", ("type", "value", "traceback"))):
   57       def __reduce__(self):
   58           exception = (self.type, self.value, None)  # tracebacks are not pickable
   59           return (ExceptionRecattr, exception)

```
- [x] real
- [ ] not real
Reason: ExceptionRecattr (loguru/_recattrs.py:46-59) is no longer a tuple, so `record["exception"] == (type, value, tb)`, len(), and repr no longer behave as the documented (type, value, traceback) tuple; upstream later restored it ('Fix exception attribute of record dict not inheriting tuple').

<!-- key: go-semver-1a07443|constraints.go|159|2d370795 -->
```

==============================================================================
go-semver-1a07443 [clean] Masterminds/semver  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): add marshalling for constraints
--- comment @ constraints.go:162  [confirmed/medium]
Zero-value Constraints do not round-trip through JSON
A zero-value Constraints (e.g. Constraints{} obtained from json.Unmarshal of an empty value, or declared as a field) marshals via cs.String() to the empty string, producing JSON `""`. But UnmarshalJSON feeds that string to NewConstraint("") , which fails ("improper constraint: "). So json.Marshal(Constraints{}) output cannot be fed back into UnmarshalJSON: marshal/unmarshal are asymmetric and unmarshaling `""` returns an error even though it is the valid marshal of a legal (empty) Constraints value.
Scenario: cs := Constraints{}; b, _ := json.Marshal(cs) yields `""`; then var c2 Constraints; json.Unmarshal(b, &c2) returns the NewConstraint error instead of succeeding with an empty Constraints.
--- diff excerpt
  150 + }
  151 + 
  152 + // MarshalJSON implements JSON.Marshaler interface.
  153 + func (cs Constraints) MarshalJSON() ([]byte, error) {
  154 + 	// we need our own encoder so we don't escape '<' and '>' which json.Marshal does
  155 + 	buf := new(bytes.Buffer)
  156 + 	enc := json.NewEncoder(buf)
  157 + 	enc.SetEscapeHTML(false)
  158 + 
  159 + 	if err := enc.Encode(cs.String()); err != nil {
  160 + 		return nil, err
  161 + 	}
  162 + 	return bytes.TrimRight(buf.Bytes(), "\n"), nil
  163 + }
  164 + 
  165   var constraintOps map[string]cfunc
  166   var constraintRegex *regexp.Regexp
  167   var constraintRangeRegex *regexp.Regexp

```
- [ ] real
- [x] not real
Reason: A zero-value Constraints is not a meaningful constraint; failing to unmarshal "" matches NewConstraint's and Version.UnmarshalJSON's rejection of empty input, so the asymmetry is an edge case, not a defect.

<!-- key: go-pflag-f216627|flag.go|510|c1fc79cb -->
```

==============================================================================
go-pflag-f216627 [clean] spf13/pflag  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): Add support to short form with equal sign: -p=value
--- comment @ flag.go:510  [confirmed/medium]
Shorthand values that legitimately begin with '=' are now silently mangled
The new `strings.TrimPrefix(shorthands[i+1:], "=")` unconditionally strips a single leading '=' from the value. Previously, `-s==foo` set the string flag to `"==foo"`... actually to `"=foo"`? No: previously `-s==foo` set the value to `"==foo"` (the raw remainder), and `-s=` set it to `"="`. Now `-s==foo` yields `"=foo"` and `-s=` yields `""` without consuming the next argument. A user who genuinely wants a value starting with '=' (or who relies on `-s=` meaning the literal "=" value, or expects `-s= x` to consume "x") now silently gets different data: e.g. `Parse([]string{"-s=", "payload"})` sets the flag to "" and leaves "payload" as a positional arg, whereas `Parse([]string{"-s", "payload"})` sets it to "payload". Silent mis-parse of user input with no error.
Scenario: FlagSet with a string shorthand 's'; parse args ["-s="] → flag is set to empty string instead of erroring or consuming a value; previously it was set to "=". Similarly parse args ["-s==x"] yields "=x" instead of "==x". Any program that passes a value starting with '=' through a shorthand (e.g. a filter expression "=-field") is silently altered.
--- diff excerpt
  146 + 	Usage       string              // help message
  147 + 	Value       Value               // value as set
  148 + 	DefValue    string              // default value (as text); for usage message
  149 + 	Changed     bool                // If the user set the value (or if left to default)
  150   	Annotations map[string][]string // used by cobra.Command  bash autocomple code
  151   }
  152   
@@ -507,7 +507,8 @@ func (f *FlagSet) parseShortArg(s string, args []string) (a []string, err error)
  507   				continue
  508   			}
  509   			if i < len(shorthands)-1 {
      - 				if e := f.setFlag(flag, shorthands[i+1:], s); e != nil {
  510 + 				v := strings.TrimPrefix(shorthands[i+1:], "=")
  511 + 				if e := f.setFlag(flag, v, s); e != nil {
  512   					err = e
  513   					return
  514   				}
@@ -554,7 +555,7 @@ func (f *FlagSet) parseArgs(args []string) (err error) {
  555   			args, err = f.parseShortArg(s, args)
  556   		}
  557   		if err != nil {
      - 		   return
  558 + 			return
  559   		}

```
- [ ] real
- [x] not real
Reason: Stripping one '=' after a shorthand is exactly the feature of this PR ('-p=value', flag.go:510), consistent with how `--long=value` parses; `-s=` giving "" and `-s==x` giving "=x" is the intended semantics.

<!-- key: go-cli-820040e|context.go|34|f27b8b05 -->
```

==============================================================================
go-cli-820040e [clean] urfave/cli  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): add context.Context to cli.Context
--- comment @ context.go:37  [confirmed/critical]
SIGINT/SIGTERM are swallowed: Ctrl-C no longer terminates the process
The first call to signal.Notify disables the Go runtime's default SIGINT/SIGTERM handling, which kills the process. Here the signal is caught on a channel and merely used to cancel the context — nothing calls os.Exit or restores default handling, so pressing Ctrl-C on a CLI app built with this library leaves the program running.
Scenario: Build an app that blocks in its Action (e.g. waiting on a long operation, ignoring the context). Send SIGINT to the process. Expected: process exits. Actual: signal is consumed by the channel, the goroutine calls cancel(), and the process keeps running.
--- diff excerpt
   21   	Command       *Command
   22   	shellComplete bool
@@ -24,6 +28,14 @@ type Context struct {
   28   // NewContext creates a new context. For use in when invoking an App or Command action.
   29   func NewContext(app *App, set *flag.FlagSet, parentCtx *Context) *Context {
   30   	c := &Context{App: app, flagSet: set, parentContext: parentCtx}
   31 + 	ctx, cancel := context.WithCancel(context.Background())
   32 + 	go func() {
   33 + 		defer cancel()
   34 + 		sigs := make(chan os.Signal, 1)
   35 + 		signal.Notify(sigs, syscall.SIGINT, syscall.SIGTERM)
   36 + 		<-sigs
   37 + 	}()
   38 + 	c.Context = ctx
   39   
   40   	if parentCtx != nil {
   41   		c.shellComplete = parentCtx.shellComplete

```
- [x] real
- [ ] not real
Reason: NewContext (context.go:31-37) calls signal.Notify for SIGINT/SIGTERM in a goroutine and only cancels a context, which disables Go's default terminate-on-signal, so Ctrl-C no longer kills an app whose Action ignores the context (and every NewContext leaks a goroutine).

<!-- key: py-attrs-504eefe|src/attr/_next_gen.py|83|113ff147 -->
```

==============================================================================
py-attrs-504eefe [clean] python-attrs/attrs  ground truth: none (clean PR)
Original commit message (hidden from the reviewer): NG: make frozen classes comfortably subclassable (#687)
--- comment @ src/attr/_next_gen.py:89  [plausible/medium]
wrap() mutates shared closure state, so a reused decorator leaks on_setattr between classes
`wrap` uses `nonlocal on_setattr` and mutates the closure variable of the `define` invocation. If the decorator object returned by `@attr.define()` form (line 114-115) is applied to more than one class — a normal usage pattern, e.g. assigning the decorator to a name and reusing it — state leaks: after decorating a subclass of a frozen class, `on_setattr` is permanently set to `setters.NO_OP` (line 101), so a subsequent *mutable* class decorated with the same decorator skips the default validation at line 88 (which requires `on_setattr is None`). Failing scenario: `d = attr.define()`; `@attr.frozen class F: x: int`; `@d class A(F): pass` (sets closure `on_setattr = NO_OP`); `@d class B: x: int` — B is mutable and should validate on setattr (that's the whole point of the change at line 87-89), but `B` gets no `__setattr__` validation because the closure's `on_setattr` is still `NO_OP` from decorating A. Fix: compute local values instead of mutating the closure (drop `nonlocal`, use local `frozen_`, `on_setattr_` variables).
Scenario: Reused decorator from `attr.define()` applied first to a frozen-subclass, then to a plain mutable class; the mutable class silently loses the promised setattr validation.
--- diff excerpt
      -         # Making this a wrapper ensures this code runs during class creation.
   78 +         """
   79 +         Making this a wrapper ensures this code runs during class creation.
   80 + 
   81 +         We also ensure that frozen-ness of classes is inherited.
   82 +         """
   83 +         nonlocal frozen, on_setattr
   84 + 
   85 +         had_on_setattr = on_setattr not in (None, setters.NO_OP)
   86 + 
   87 +         # By default, mutable classes validate on setattr.
   88 +         if frozen is False and on_setattr is None:
   89 +             on_setattr = setters.validate
   90 + 
   91 +         # However, if we subclass a frozen class, we inherit the immutability
   92 +         # and disable on_setattr.
   93 +         for base_cls in cls.__bases__:
   94 +             if base_cls.__setattr__ is _frozen_setattrs:
   95 +                 if had_on_setattr:
   96 +                     raise ValueError(
   97 +                         "Frozen classes can't use on_setattr "
   98 +                         "(frozen-ness was inherited)."
   99 +                     )
  100 + 

```
- [x] real
- [ ] not real
Reason: `wrap` (src/attr/_next_gen.py:83-101) uses `nonlocal frozen, on_setattr` and rewrites them, so a decorator from `attr.define()` reused on several classes carries NO_OP/validate from one class to the next (losing setattr validation, or raising the frozen ValueError spuriously).

<!-- key: go-testify-c5d7a69-d|assert/assertion_order.go|10|f148aa98 -->
```

==============================================================================
go-testify-c5d7a69-d [bug] stretchr/testify  ground truth: mock/mock.go:[366]
Original commit message (hidden from the reviewer): Fixes #300 - Fix backwards-incompatible change
--- comment @ assert/assertion_order.go:13  [plausible/high]
isOrdered panics when object is nil
reflect.TypeOf(nil) returns nil, so calling .Kind() on it panics with a nil-pointer dereference. Public API functions like IsIncreasing(t, nil) crash the test binary instead of returning a graceful failure.
Scenario: assert.IsIncreasing(t, nil) — reflect.TypeOf(nil).Kind() panics: 'invalid memory address or nil pointer dereference'. Expected: return false (or Fail with a message) instead of panicking.
--- diff excerpt
    1 + package assert
    2 + 
    3 + import (
    4 + 	"fmt"
    5 + 	"reflect"
    6 + )
    7 + 
    8 + // isOrdered checks that collection contains orderable elements.
    9 + func isOrdered(t TestingT, object interface{}, allowedComparesResults []CompareType, failMessage string, msgAndArgs ...interface{}) bool {
   10 + 	objKind := reflect.TypeOf(object).Kind()
   11 + 	if objKind != reflect.Slice && objKind != reflect.Array {
   12 + 		return false
   13 + 	}
   14 + 
   15 + 	objValue := reflect.ValueOf(object)
   16 + 	objLen := objValue.Len()
   17 + 
   18 + 	if objLen <= 1 {
   19 + 		return true
   20 + 	}
   21 + 
   22 + 	value := objValue.Index(0)
   23 + 	valueInterface := value.Interface()
   24 + 	firstValueKind := value.Kind()

```
- [ ] real
- [x] not real
Reason: Only an untyped literal nil reaches `reflect.TypeOf(nil).Kind()`; a nil slice is typed and works, and in a test helper the panic still fails the test, so this is an unrealistic edge case rather than a real defect.

<!-- key: go-mux-ef912dd-d|mux.go|294|f2f939ce -->
```

==============================================================================
go-mux-ef912dd-d [bug] gorilla/mux  ground truth: route.go:[45, 46]
Original commit message (hidden from the reviewer): [bugfix] Clear matchErr when traversing subrouters.
--- comment @ mux.go:294  [plausible/medium]
OmitRouterFromContext sets a field that is never read / not propagated
OmitRouterFromContext assigns `r.omitRouterFromContext`, but this is not part of routeConf (copyRouteConf), and the diff does not show any change to the request-context-building code that would honour the flag. If the field isn't consulted where the Router is added to the request context (or isn't copied to routes/subrouters that do the serving), the option silently does nothing, contrary to its documented effect that RouterFromRequest yields nil.
Scenario: `r := NewRouter(); r.OmitRouterFromContext(true); r.HandleFunc("/", h)` — a request served by r still finds a non-nil Router via the context, so RouterFromRequest(req) does not return nil, violating the doc comment on lines 289-292. (Only report if the field is genuinely never read in this PR; the flag must also be checked in the contextVARS/ServeHTTP path.)
--- diff excerpt
### mux.go
@@ -286,6 +286,15 @@ func (r *Router) OmitRouteFromContext(value bool) *Router {
  286   	return r
  287   }
  288   
  289 + // OmitRouterFromContext defines the behavior of omitting the Router from the
  290 + // http.Request context.
  291 + //
  292 + // RouterFromRequest will yield nil with this option.
  293 + func (r *Router) OmitRouterFromContext(value bool) *Router {
  294 + 	r.omitRouterFromContext = value
  295 + 	return r
  296 + }
  297 + 
  298   // UseEncodedPath tells the router to match the encoded original path
  299   // to the routes.
  300   // For eg. "/path/foo%2Fbar/to" will match the path "/path/{var}/to".

```
- [x] real
- [ ] not real
Reason: At the PR head (head_sha + head_patch), `omitRouterFromContext` is neither declared on Router/routeConf nor read anywhere; `go build` fails with 'r.omitRouterFromContext undefined', so the option is broken (it doesn't even compile, which is worse than the described no-op).

<!-- key: go-semver-890374e-d|constraints.go|297|771a25a3 -->
```

==============================================================================
go-semver-890374e-d [bug] Masterminds/semver  ground truth: version.go:[550, 551, 552, 553]
Original commit message (hidden from the reviewer): Fix handling prerelease when sorting alphanum and num
--- comment @ constraints.go:297  [confirmed/high]
constraintLessThan ignores dirty constraints, breaking <1.x / <1.1.x wildcards
The old dirty-handling block was deleted and replaced with an unconditional `v.Compare(c.con) < 0`. For a constraint like `<1.x`, parseConstraint sets minorDirty and coerces the constraint version to 1.0.0, so a plain Compare returns false for 1.1.1 even though 1.1.1 is inside 1.x and must satisfy `<1.x`. Same for `<1.1.x` vs `1.1.500` (coerced to 1.1.0). Existing tests `{'<1.x','1.1.1',true}` and `{'<1.1.x','1.1.500',true}` now fail.
Scenario: NewConstraint("<1.x").Check("1.1.1") returns false; it should return true (the old dirty-aware path returned true, and TestConstraintsCheck asserts it).
--- diff excerpt
  296   
      - 	if !c.dirty {
      - 		return v.Compare(c.con) < 0
      - 	}
      - 
      - 	if v.Major() > c.con.Major() {
      - 		return false
      - 	} else if v.Minor() > c.con.Minor() && !c.minorDirty {
      - 		return false
      - 	}
      - 
      - 	return true
  297 + 	return v.Compare(c.con) < 0
  298   }
  299   
  300   func constraintGreaterThanEqual(v Version, c *constraint) bool {
@@ -361,7 +377,6 @@ func constraintTildeOrEqual(v Version, c *constraint) bool {
  377   	}
  378   
  379   	if c.dirty {
      - 		c.msg = constraintMsg["~"]
  380   		return constraintTilde(v, c)
  381   	}
  382   

```
- [x] real
- [ ] not real
Reason: The head_patch replaces dirty handling in constraintLessThan with a plain `v.Compare(c.con) < 0` (constraints.go:297); running the head's own tests fails 'Constraint <1.x failing with 1.1.1' and '<1.1.x failing with 1.1.500'.

<!-- key: go-semver-890374e-d|constraints.go|192|33955e0c -->
```

==============================================================================
go-semver-890374e-d [bug] Masterminds/semver  ground truth: version.go:[550, 551, 552, 553]
Original commit message (hidden from the reviewer): Fix handling prerelease when sorting alphanum and num
--- comment @ constraints.go:192  [confirmed/medium]
Optional major group lets version-less constraints like ">=" parse as 0.0.0
Making the major group optional (`(...)?`) combined with the new `m[3] == ""` branch means a constraint consisting of only an operator (e.g. `">="`, `"< "`, `"~ "`) now matches constraintRegex and is coerced to a dirty 0.0.0 constraint instead of returning the "improper constraint" error. Previously parseConstraint returned an error for these inputs.
Scenario: parseConstraint(">=") returns a constraint (0.0.0, dirty) instead of an error; previously it returned `improper constraint: >=`.
--- diff excerpt
### constraints.go
@@ -189,14 +189,14 @@ func parseConstraint(c string) (*constraint, error) {
  189   	minorDirty := false
  190   	patchDirty := false
  191   	dirty := false
      - 	if isX(m[3]) {
  192 + 	if isX(m[3]) || m[3] == "" {
  193   		ver = "0.0.0"
  194   		dirty = true
  195   	} else if isX(strings.TrimPrefix(m[4], ".")) || m[4] == "" {
  196   		minorDirty = true
  197   		dirty = true
  198   		ver = fmt.Sprintf("%s.0.0%s", m[3], m[6])
      - 	} else if isX(strings.TrimPrefix(m[5], ".")) {
  199 + 	} else if isX(strings.TrimPrefix(m[5], ".")) || m[5] == "" {
  200   		dirty = true
  201   		patchDirty = true
  202   		ver = fmt.Sprintf("%s%s.0%s", m[3], m[4], m[6])

```
- [x] real
- [ ] not real
Reason: With the major group made optional in cvRegex plus the `m[3] == ""` branch (constraints.go:192), I verified NewConstraint(">="), ("< "), ("~ ") now succeed as a match-all 0.0.0 constraint, whereas the base commit returns 'improper constraint'; malformed input is silently accepted.

<!-- key: js-validator-js-050a424-d|src/lib/isMailtoURI.js|25|3b6b80b9 -->
```

==============================================================================
js-validator-js-050a424-d [bug] validatorjs/validator.js  ground truth: src/lib/isMobilePhone.js:[46]
Original commit message (hidden from the reviewer): fix(isMobilePhone): regex for Pakistan(PK) (#1778)
--- comment @ src/lib/isMailtoURI.js:25  [plausible/medium]
cc/bcc values are not URL-decoded before isEmail validation
Query-string values in a URI are percent-encoded. The code stores `value` raw and passes it to `isEmail`, so any encoded character (including `%40` for `@`) fails validation, while the RFC-valid URI it came from is legitimate.
Scenario: `validator.isMailtoURI('mailto:foo@bar.com?cc=bar%40baz.com')` — the cc value is stored as `'bar%40baz.com'`, `isEmail('bar%40baz.com')` returns `false`, so `isMailtoURI` returns `false`. A valid mailto URI containing a properly encoded cc address should return `true`.
--- diff excerpt
   13 +     return false;
   14 +   }
   15 + 
   16 +   for (const q of queryParams) {
   17 +     const [key, value] = q.split('=');
   18 + 
   19 +     // checked for invalid and duplicated query params
   20 +     if (key && !allowedParams.has(key)) {
   21 +       isParseFailed = true;
   22 +       break;
   23 +     }
   24 + 
   25 +     if (value && (key === 'cc' || key === 'bcc')) {
   26 +       query[key] = value;
   27 +     }
   28 + 
   29 +     if (key) {
   30 +       allowedParams.delete(key);
   31 +     }
   32 +   }
   33 + 
   34 +   return isParseFailed ? false : query;
   35 + }
   36 + 

```
- [x] real
- [ ] not real
Reason: parseMailtoQueryString (src/lib/isMailtoURI.js:17-26) stores the raw percent-encoded value and passes it to isEmail, so a valid RFC 6068 URI such as `mailto:a@b.com?cc=bar%40baz.com` (as URL encoders produce) returns false; moderate confidence, since it's a false negative on encoded input.

<!-- key: go-semver-890374e-d|constraints.go|264|35dbb8c2 -->
```

==============================================================================
go-semver-890374e-d [bug] Masterminds/semver  ground truth: version.go:[550, 551, 552, 553]
Original commit message (hidden from the reviewer): Fix handling prerelease when sorting alphanum and num
--- comment @ constraints.go:264  [confirmed/high]
patchDirty constraintGreaterThan rejects same-minor versions: >1.1 no longer matches 1.1.1
Because parseConstraint now treats `1.1` as patchDirty (the new `m[5] == ""` branch), `>1.1` reaches the new patchDirty branch, which returns `v.Minor() > c.con.Minor()`. For 1.1.1 that is `1 > 1` = false, but the existing test `{' >1.1, <2', '1.1.1', true}` (TestConstraintsCheck and TestConstraintsValidate) requires 1.1.1 to satisfy `>1.1`. The old code (plain Compare) returned true.
Scenario: NewConstraint(">1.1, <2").Check("1.1.1") returns false; should be true.
--- diff excerpt
  247 + 			if v.Prerelease() != "" || c.con.Prerelease() != "" {
  248 + 				return comparePrerelease(v.Prerelease(), c.con.Prerelease()) != 0
  249 + 			}
  250 + 			return false
  251   		}
      - 
      - 		return false
  252   	}
  253   
  254   	return !v.Equal(c.con)
@@ -257,6 +263,26 @@ func constraintGreaterThan(v Version, c *constraint) bool {
  263   		return false
  264   	}
  265   
  266 + 	if !c.dirty {
  267 + 		return v.Compare(c.con) == 1
  268 + 	}
  269 + 
  270 + 	if v.Major() > c.con.Major() {
  271 + 		return true
  272 + 	} else if v.Major() < c.con.Major() {
  273 + 		return false
  274 + 	} else if c.minorDirty {
  275 + 		// This is a range case such as >11. When the version is something like

```
- [x] real
- [ ] not real
Reason: After the patch '1.1' is patchDirty and constraintGreaterThan returns `v.Minor() > c.con.Minor()` (constraints.go:278-281); the head's tests fail with "Constraint '>1.1, <2' failing with '1.1.1'" in both TestConstraintsCheck and TestConstraintsValidate.

<!-- key: go-mux-976b536-d|mux.go|293|09aaabe6 -->
```

==============================================================================
go-mux-976b536-d [bug] gorilla/mux  ground truth: route.go:[90]
Original commit message (hidden from the reviewer): Fixed processing of multiple queries for the same path
--- comment @ mux.go:293  [plausible/high]
OmitRouterFromContext only sets the field; nothing reads omitRouterFromContext, so the documented behavior never happens
The PR adds `OmitRouterFromContext`, which sets `r.omitRouterFromContext`, and documents that `RouterFromRequest` will then yield nil. However, no other code in the diff (or existing code) checks `omitRouterFromContext` in `ServeHTTP`/`Vars`/context injection — the analogous `omitRouteFromContext` flag is consulted where the route is put into the context, but the new router flag is never consulted anywhere. So calling `OmitRouterFromContext(true)` has no effect.
Scenario: Build a router: `r := NewRouter(); r.OmitRouterFromContext(true); r.HandleFunc("/x", h)`. Issue a request through `r.ServeHTTP`. Expected per the doc comment: `RouterFromRequest(req)` returns nil. Actual: the router is still stored in the request context, so `RouterFromRequest(req)` returns `r` — the new option is a no-op.
--- diff excerpt
### mux.go
@@ -286,6 +286,15 @@ func (r *Router) OmitRouteFromContext(value bool) *Router {
  286   	return r
  287   }
  288   
  289 + // OmitRouterFromContext defines the behavior of omitting the Router from the
  290 + // http.Request context.
  291 + //
  292 + // RouterFromRequest will yield nil with this option.
  293 + func (r *Router) OmitRouterFromContext(value bool) *Router {
  294 + 	r.omitRouterFromContext = value
  295 + 	return r
  296 + }
  297 + 
  298   // UseEncodedPath tells the router to match the encoded original path
  299   // to the routes.
  300   // For eg. "/path/foo%2Fbar/to" will match the path "/path/{var}/to".

```
- [x] real
- [ ] not real
Reason: At the PR head the field `omitRouterFromContext` is never declared or consulted (grep finds only the setter at mux.go:281); `go build` fails with 'r.omitRouterFromContext undefined', so the documented RouterFromRequest-nil behaviour cannot work.

<!-- key: go-gin-5c00df8-d|context.go|1059|69de6767 -->
```

==============================================================================
go-gin-5c00df8-d [bug] gin-gonic/gin  ground truth: render/data.go:[7, 17, 18]
Original commit message (hidden from the reviewer): fix(render): write content length in Data.Render (#4206)
--- comment @ context.go:1073  [plausible/low]
Scheme() can return values other than "http" or "https", violating its documented contract
The doc comment on line 1050 states Scheme() returns the HTTP scheme "http" or "https". However, the implementation returns the raw value of X-Forwarded-Proto, X-Forwarded-Protocol, X-Url-Scheme, or Request.URL.Scheme without normalising or validating it. A client or misconfigured proxy sending `X-Forwarded-Proto: HTTPS` causes Scheme() to return "HTTPS"; any caller doing `c.Scheme() == "https"` (the natural usage per the docstring) would incorrectly evaluate to false. Similarly, a header value like `https, http` (sent by chained proxies) is returned verbatim.

Concrete failing scenario:
- Build a request with `Header.Set("X-Forwarded-Proto", "HTTPS")` on a plain HTTP server (TLS == nil).
- Call `c.Scheme()`.
- Current behaviour: returns `"HTTPS"`.
- Expected (per docstring): returns `"https"`.
Scenario: func TestSchemeCaseInsensitive(t *testing.T) {
  c, _ := CreateTestContext(httptest.NewRecorder())
  c.Request, _ = http.NewRequest(http.MethodGet, "/", nil)
  c.Request.Header.Set("X-Forwarded-Proto", "HTTPS")
  assert.Equal(t, "https", c.Scheme()) // fails: returns "HTTPS"
}
--- diff excerpt
 1061 + 	}
 1062 + 	if scheme := c.requestHeader("X-Forwarded-Protocol"); scheme != "" {
 1063 + 		return scheme
 1064 + 	}
 1065 + 	if ssl := c.requestHeader("X-Forwarded-Ssl"); ssl == "on" {
 1066 + 		return "https"
 1067 + 	}
 1068 + 	if scheme := c.requestHeader("X-Url-Scheme"); scheme != "" {
 1069 + 		return scheme
 1070 + 	}
 1071 + 	if scheme := c.Request.URL.Scheme; scheme != "" {
 1072 + 		return scheme
 1073 + 	}
 1074 + 	return "http"
 1075 + }
 1076 + 
 1077   func (c *Context) requestHeader(key string) string {
 1078   	return c.Request.Header.Get(key)
 1079   }

```
- [ ] real
- [x] not real
Reason: Scheme() returns proxy-supplied header values verbatim, which is a common, intended passthrough; proxies send lowercase 'http'/'https', and the casing/normalisation nit is a minor doc-precision point rather than a defect.

<!-- key: js-date-fns-311080f-d|src/milliseconds/index.ts|29|748c7437 -->
```

==============================================================================
js-date-fns-311080f-d [bug] date-fns/date-fns  ground truth: src/differenceInDays/index.js:[46, 47]
Original commit message (hidden from the reviewer): No longer return -0 when days are the same (#606) (fixes #544)
--- comment @ src/milliseconds/index.ts:34  [plausible/medium]
Doc examples use singular keys (year/month) but the function only reads plural keys (years/months)
The new docblock shows `milliseconds({ year: 1 })` and `milliseconds({ month: 3 })`, but the implementation destructures `years` and `months`. A caller following the documented API passes `{ month: 3 }`, the destructured `months` is `undefined`, all the `if (months)` guards are skipped, and the function silently returns `0` instead of `7889238000`.
Scenario: Call `milliseconds({ month: 3 })` exactly as the new doc example shows. Current behavior: returns `0`. Expected: `7889238000`. Either the docs or the destructuring must be corrected to match the `Duration` type.
--- diff excerpt
   22 +  *
   23 +  * @param {Duration} duration - the object with years, months, weeks, days, hours, minutes and seconds to be added. Positive decimals will be rounded using `Math.floor`, decimals less than zero will be rounded using `Math.ceil`.
   24 +  * @returns {number} the milliseconds
   25 +  * @throws {TypeError} 1 argument required
   26 +  *
   27 +  * @example
   28 +  * // 1 year in milliseconds
   29 +  * milliseconds({ year: 1 })
   30 +  * //=> 31556952000
   31 +  *
   32 +  * // 3 months in milliseconds
   33 +  * milliseconds({ month: 3 })
   34 +  * //=> 7889238000
   35 +  */
   36 + export default function milliseconds({
   37 +   years,
   38 +   months,
   39 +   weeks,
   40 +   days,
   41 +   hours,
   42 +   minutes,
   43 +   seconds
   44 + }: Duration): number {
   45 +   requiredArgs(1, arguments)

```
- [x] real
- [ ] not real
Reason: The new docblock examples call `milliseconds({ year: 1 })` / `({ month: 3 })`, but the function destructures `years`/`months` (src/milliseconds/index.ts:36-50), so following the documented API returns 0 (in JS) or fails type-checking; it's a wrong public doc contract that should be fixed (docs-only, moderate confidence).

<!-- key: py-click-e4bb120-d|click/_termui_impl.py|399|46e477a4 -->
```

==============================================================================
py-click-e4bb120-d [bug] pallets/click  ground truth: click/core.py:[948, 949]; click/formatting.py:[201, 203, 204, 205, 206]
Original commit message (hidden from the reviewer): fix newline wrapping in option help
--- comment @ click/_termui_impl.py:399  [plausible/high]
shlex_quote treats multi-word PAGER command as a single argument
_tempfilepager receives the pager command from $PAGER (click/_termui_impl.py:318), which is commonly multi-word, e.g. PAGER="less -R". The new code applies shlex_quote to the whole command string, turning it into one quoted word (`'less -R'` / `less\ -R`) instead of a command plus argument. Previously it was passed through verbatim. The invocation now fails or interprets the entire PAGER string as one program name.
Scenario: Set PAGER='less -R' on POSIX (WIN branch routes PAGER to _tempfilepager only on Windows, but the same code path is used for the 'more <' default at line 323 where cmd contains a space). Call click.echo_via_pager('x'). os.system runs `more\ <\ file` / the quoted string as a single command name; the shell reports 'command not found' instead of paging.
--- diff excerpt
  329       os.close(fd)
  330       try:
      -         if hasattr(os, 'system') and os.system('more "%s"' % filename) == 0:
  331 +         if hasattr(os, 'system') and os.system("more %s" % shlex_quote(filename)) == 0:
  332               return _pipepager(generator, 'more', color)
  333           return _nullpager(stdout, generator, color)
  334       finally:
@@ -396,7 +396,7 @@ def _tempfilepager(generator, cmd, color):
  396       with open_stream(filename, 'wb')[0] as f:
  397           f.write(text.encode(encoding))
  398       try:
      -         os.system(cmd + ' "' + filename + '"')
  399 +         os.system("%s %s" % (shlex_quote(cmd), shlex_quote(filename)))
  400       finally:
  401           os.unlink(filename)
  402   
@@ -441,8 +441,11 @@ def edit_file(self, filename):
  441           else:
  442               environ = None
  443           try:
      -             c = subprocess.Popen('%s "%s"' % (editor, filename),
      -                                  env=environ, shell=True)
  444 +             c = subprocess.Popen(
  445 +                 "%s %s" % (shlex_quote(editor), shlex_quote(filename)),

```
- [x] real
- [ ] not real
Reason: `_tempfilepager` now runs `os.system("%s %s" % (shlex_quote(cmd), ...))` (click/_termui_impl.py:399), so a multi-word command such as the Windows default 'more <' (line 323) or PAGER='less -R' gets quoted into a single nonexistent program name and paging breaks.

<!-- key: py-toolz-9bc7739-d|toolz/functoolz/core.py|112|d743aed1 -->
```

==============================================================================
py-toolz-9bc7739-d [bug] pytoolz/toolz  ground truth: toolz/curried.py:[49]; toolz/dicttoolz/core.py:[39, 40, 41]
Original commit message (hidden from the reviewer): only toolz.curried.merge_with fails on no dicts
--- comment @ toolz/functoolz/core.py:112  [confirmed/high]
Memoize cache key ignores keyword argument values
The cache key is `(args, frozenset(kwargs))`, which contains only the keyword names, not their values. Two calls with different keyword values hash to the same key, so the first result is wrongly reused for the second.
Scenario: Call `f(x=1)` then `f(x=2)` on a memoized function. Both build key `(( ), frozenset({'x'}))`, so the second call returns the cached result `1` instead of `2` (and never calls `f`). Expected: `f(x=2) == 2`.
--- diff excerpt
      -             in_cache = args in cache
  104 +             key = (args, frozenset(kwargs))
  105 +             in_cache = key in cache
  106           except TypeError:
  107               raise TypeError("Arguments to memoized function must be hashable")
  108   
  109           if in_cache:
      -             return cache[args]
  110 +             return cache[key]
  111           else:
      -             result = f(*args)
      -             cache[args] = result
  112 +             result = f(*args, **kwargs)
  113 +             cache[key] = result
  114               return result
  115 + 
  116       memof.__name__ = f.__name__
  117       memof.__doc__ = f.__doc__
  118       return memof

```
- [x] real
- [ ] not real
Reason: The key `(args, frozenset(kwargs))` (toolz/functoolz/core.py:104) hashes only keyword names; I ran it at the head: `f = memoize(lambda x=0: x); f(x=1), f(x=2)` returns `1 1`.

<!-- key: py-marshmallow-0a56c92-d|marshmallow/fields.py|1169|6e0c040e -->
```

==============================================================================
py-marshmallow-0a56c92-d [bug] marshmallow-code/marshmallow  ground truth: marshmallow/validate.py:[65]
Original commit message (hidden from the reviewer): Fix URL validator for ipv6 (brackets required always)
--- comment @ marshmallow/fields.py:1169  [plausible/high]
`self.key_container` is referenced but never initialized, so a bare `fields.Dict()` crashes
`__init__` never sets `key_container`, yet `_serialize` and `_deserialize` check `not self.value_container and not self.key_container`. Even `fields.Dict()` with no arguments raises AttributeError on the very first serialize/deserialize call, breaking the previously working unvalidated `Dict` behavior used across tests/base.py (`various_data = fields.Dict()`).
Scenario: `UserSchema().dump(User('x'))` where `various_data = fields.Dict()` -> AttributeError: 'Dict' object has no attribute 'key_container'. Previously the raw mapping was returned.
--- diff excerpt
 1157 +                                  'marshmallow.base.FieldABC')
 1158 +             self.value_container = values()
 1159           else:
 1160 +             if not isinstance(values, FieldABC):
 1161 +                 raise ValueError('The instances of the dict '
 1162 +                                  'elements must be of type '
 1163 +                                  'marshmallow.base.FieldABC')
 1164 +             self.value_container = values
 1165 + 
 1166 +     def _serialize(self, value, attr, obj):
 1167 +         if value is None:
 1168 +             return None
 1169 +         if not self.value_container and not self.key_container:
 1170 +             return value
 1171 +         if isinstance(value, collections.Mapping):
 1172 +             return {
 1173 +                 key: self.container._serialize(item, attr, obj)
 1174 +                 for key, item in value.items()
 1175 +             }
 1176 +         self.fail('invalid')
 1177 + 
 1178 +     def _deserialize(self, value, attr, data):
 1179 +         if not isinstance(value, collections.Mapping):
 1180               self.fail('invalid')

```
- [x] real
- [ ] not real
Reason: Dict.__init__ (marshmallow/fields.py:1146-1164) never sets `key_container` and there is no class attribute or __getattr__, so for a bare `fields.Dict()` (value_container None) `_serialize`/`_deserialize` evaluate `self.key_container` and raise AttributeError (and `self.container` is also undefined).

<!-- key: go-semver-dc380bb-d|version.go|442|f778fe97 -->
```

==============================================================================
go-semver-dc380bb-d [bug] Masterminds/semver  ground truth: constraints.go:[67, 68, 71, 72, 73, 74, 75]
Original commit message (hidden from the reviewer): Fix issue where Validate returns wrong message
--- comment @ version.go:442  [confirmed/high]
Version.Scan silently fails on non-string values (e.g. []byte from databases)
`s, _ = value.(string)` ignores whether the type assertion succeeded. Database drivers (e.g. database/sql with Postgres/MySQL varchar columns) commonly pass values as `[]byte`, not `string`. When that happens the assertion silently fails, `s` stays "", and `NewVersion("")` returns an "Invalid Semantic Version" error — Scan fails even though the column contains a perfectly valid version string. It also fails to treat SQL NULL (nil) gracefully, which scanners typically do.
Scenario: Scan a version column via database/sql where the driver yields `[]byte("1.2.3")`. Expected: v parses to 1.2.3. Actual: error `Invalid Semantic Version` because value.(string) failed silently.
--- diff excerpt
    4   	"bytes"
    5 + 	"database/sql/driver"
    6   	"encoding/json"
    7   	"errors"
    8   	"fmt"
@@ -435,6 +436,28 @@ func (v Version) MarshalJSON() ([]byte, error) {
  436   	return json.Marshal(v.String())
  437   }
  438   
  439 + // Scan implements the SQL.Scanner interface.
  440 + func (v *Version) Scan(value interface{}) error {
  441 + 	var s string
  442 + 	s, _ = value.(string)
  443 + 	temp, err := NewVersion(s)
  444 + 	if err != nil {
  445 + 		return err
  446 + 	}
  447 + 	v.major = temp.major
  448 + 	v.minor = temp.minor
  449 + 	v.patch = temp.patch
  450 + 	v.pre = temp.pre
  451 + 	v.metadata = temp.metadata
  452 + 	v.original = temp.original
  453 + 	return nil

```
- [x] real
- [ ] not real
Reason: `s, _ = value.(string)` (version.go:477) ignores []byte values, which database/sql passes straight to Scanners from drivers like go-sql-driver/mysql, so scanning a valid '1.2.3' column fails with Invalid Semantic Version (and NULL isn't handled).

<!-- key: py-toolz-c696ac6-d|toolz/itertoolz.py|286|abb5cf96 -->
```

==============================================================================
py-toolz-c696ac6-d [bug] pytoolz/toolz  ground truth: toolz/dicttoolz.py:[57]
Original commit message (hidden from the reviewer): Also fix merge_with
--- comment @ toolz/itertoolz.py:286  [confirmed/medium]
isiterable returns False for old-style iterable objects without __iter__
`iter(x)` succeeds not only for objects with `__iter__` but also for objects defining only `__getitem__` (sequence protocol). Replacing the try/except with `hasattr(x, '__iter__')` breaks such objects, which the language considers iterable.
Scenario: ```python
class Seq:
    def __getitem__(self, i):
        return [10, 20, 30][i]  # raises IndexError to terminate iteration
isiterable(Seq())
```
Old code returns True (iter(Seq()) works, `list(Seq()) == [10, 20, 30]`); new code returns False. Also, objects raising TypeError from `iter()` deliberately (non-iterable by contract with __getitem__) differ.
--- diff excerpt
### toolz/itertoolz.py
@@ -283,11 +283,7 @@ def isiterable(x):
  283       >>> isiterable(5)
  284       False
  285       """
      -     try:
      -         iter(x)
      -         return True
      -     except TypeError:
      -         return False
  286 +     return hasattr(x, "__iter__")
  287   
  288   
  289   def isdistinct(seq):

```
- [x] real
- [ ] not real
Reason: Replacing `iter(x)` with `hasattr(x, '__iter__')` (toolz/itertoolz.py:286) returns False for sequence-protocol objects that define only __getitem__ (and for str on Python 2, which toolz supports), changing a public predicate's result.

<!-- key: go-cli-08f5c5d-d|flag_map_impl.go|61|9e955508 -->
```

==============================================================================
go-cli-08f5c5d-d [bug] urfave/cli  ground truth: flag_impl.go:[15, 16, 59, 60, 110, 111, 112]
Original commit message (hidden from the reviewer): Fix:(issue_1071) Add non duplicated flag checkeikdcclkkujufrdvecfbjgjjcuchtvbvuefriijgehvh
--- comment @ flag_map_impl.go:61  [confirmed/medium]
Panic instead of error when map value Get() does not yield type T
The old code did a comma-ok type assertion and returned `fmt.Errorf("unable to cast %v", ...)` when `i.value.Get()` did not return a value assignable to T. The new code uses an unchecked assertion `i.value.Get().(T)`, which panics on mismatch instead of returning an error. A custom ValueCreator whose Get() returns `any(nil)` or a differently-typed value (e.g. Get returns int64 while T is int) now crashes the whole process during flag parsing, taking down the CLI app on a user-supplied flag value.
Scenario: Register a MapBase-based flag (e.g. via a custom flag type) whose underlying value creator's Get() returns a nil or non-T value (such custom creators are permitted by the ValueCreator interface). Run `app --mapflag key=value`. Old code: Set returns an 'unable to cast' error, app prints a usage error and exits gracefully. New code: unrecovered panic 'interface conversion: interface {} is nil, not T', app crashes with a stack trace.
--- diff excerpt
### flag_map_impl.go
@@ -58,11 +58,7 @@ func (i *MapBase[T, C, VC]) Set(value string) error {
   58   		if err := i.value.Set(value); err != nil {
   59   			return err
   60   		}
      - 		tmp, ok := i.value.Get().(T)
      - 		if !ok {
      - 			return fmt.Errorf("unable to cast %v", i.value)
      - 		}
      - 		(*i.dict)[key] = tmp
   61 + 		(*i.dict)[key] = i.value.Get().(T)
   62   	}
   63   
   64   	return nil

```
- [ ] real
- [x] not real
Reason: The only MapBase instantiation is StringMap (flag_string_map.go:5) whose stringValue.Get returns string, so the unchecked `.(T)` only panics with a broken custom ValueCreator, which is a programmer error rather than user input.

<!-- key: go-mux-2b030fc-d|mux.go|293|442aaeb2 -->
```

==============================================================================
go-mux-2b030fc-d [bug] gorilla/mux  ground truth: route.go:[55, 56, 69, 70, 71, 72, 73, 74, 75, 76, 77, 78]
Original commit message (hidden from the reviewer): Fix gorilla#739: Fixed handling of invalid query params
--- comment @ mux.go:293  [plausible/high]
OmitRouterFromContext references a field never declared in this PR
The diff only adds the OmitRouterFromContext method to mux.go; no struct-field declaration for omitRouterFromContext appears anywhere in the diff (OmitRouteFromContext's field omitRouteFromContext is separate and already existed). If the PR truly changes only mux.go and route.go, r.omitRouterFromContext is undefined and the package does not compile. Concrete failure: `go test ./...` fails with "r.omitRouterFromContext undefined (type *Router has no field or method omitRouterFromContext)".
Scenario: Run go build/go test on the PR; compile error on mux.go:294.
--- diff excerpt
### mux.go
@@ -286,6 +286,15 @@ func (r *Router) OmitRouteFromContext(value bool) *Router {
  286   	return r
  287   }
  288   
  289 + // OmitRouterFromContext defines the behavior of omitting the Router from the
  290 + // http.Request context.
  291 + //
  292 + // RouterFromRequest will yield nil with this option.
  293 + func (r *Router) OmitRouterFromContext(value bool) *Router {
  294 + 	r.omitRouterFromContext = value
  295 + 	return r
  296 + }
  297 + 
  298   // UseEncodedPath tells the router to match the encoded original path
  299   // to the routes.
  300   // For eg. "/path/foo%2Fbar/to" will match the path "/path/{var}/to".

```
- [x] real
- [ ] not real
Reason: At the PR head mux.go:281 assigns `r.omitRouterFromContext` but no such field exists on Router or routeConf; I ran `go build` and it fails with 'r.omitRouterFromContext undefined'.

<!-- key: py-dateutil-de868a6-d|dateutil/rrule.py|1571|526d9aed -->
```

==============================================================================
py-dateutil-de868a6-d [bug] dateutil/dateutil  ground truth: dateutil/tz/tz.py:[1416]
Original commit message (hidden from the reviewer): Fixes how the code handles the default timezone with the GNU C Lib
--- comment @ dateutil/rrule.py:1571  [plausible/medium]
TZID lookup is done against an upper-cased name, so real-zone lookups silently fail
`_parse_rfc` upper-cases the whole input string (`s = s.upper()`, line 1505) before parsing. The new code takes `tzkey` from that upper-cased string and passes it to `tz.gettz(tzkey)`. IANA zone names are case-sensitive ('America/New_York' works, 'AMERICA/NEW_YORK' does not), so `gettz` returns None, which is silently accepted and the DTSTART stays naive — no error, wrong results. Using `tzinfos.get` also fails for any dict key whose case doesn't match the upper-cased TZID.
Scenario: Call `rrulestr('DTSTART;TZID=America/New_York:19970902T090000\nRRULE:FREQ=YEARLY;COUNT=2')`. The parsed TZID key is 'AMERICA/NEW_YORK'; `tz.gettz` returns None, `dtstart.replace(tzinfo=None)` effectively leaves the datetime naive, and `list(rrule)` yields naive local datetimes instead of datetimes in America/New_York. It should either attach the New York zone or raise, not silently produce naive times.
--- diff excerpt
   23 + from . import tz
   24   
   25   # For warning about deprecation of until and count
   26   from warnings import warn
@@ -1563,8 +1564,14 @@ def _parse_rfc(self, s,
 1564                       # RFC 5445 3.8.2.4: The VALUE parameter is optional, but
 1565                       # may be found only once.
 1566                       value_found = False
 1567 +                     TZID = None
 1568                       valid_values = {"VALUE=DATE-TIME", "VALUE=DATE"}
 1569                       for parm in parms:
 1570 +                         if parm.startswith("TZID="):
 1571 +                             tzkey = parm.split('TZID=')[-1]
 1572 +                             tzlookup = tzinfos.get if tzinfos else tz.gettz
 1573 +                             TZID = tzlookup(tzkey)
 1574 +                             continue
 1575                           if parm not in valid_values:
 1576                               raise ValueError("unsupported DTSTART parm: "+parm)
 1577                           else:
@@ -1577,6 +1584,11 @@ def _parse_rfc(self, s,
 1584                           from dateutil import parser
 1585                       dtstart = parser.parse(value, ignoretz=ignoretz,
 1586                                              tzinfos=tzinfos)
 1587 +                     if TZID is not None:

```
- [x] real
- [ ] not real
Reason: _parse_rfc does `s = s.upper()` (dateutil/rrule.py:1505) before the new TZID code passes the upper-cased key to tz.gettz/tzinfos.get, so case-sensitive zones like 'America/New_York' or mixed-case tzinfos keys are not found and DTSTART silently stays naive; upstream later fixed this with TZID_NAMES.

<!-- key: go-cli-7135fdb-d|flag_mutex.go|32|b87f63bf -->
```

==============================================================================
go-cli-7135fdb-d [bug] urfave/cli  ground truth: docs.go:[110, 111, 112]; flag_impl.go:[73, 74, 75, 76, 256, 257, 258, 259, 260]
Original commit message (hidden from the reviewer): Fix: Make DefaultText behaviour consistent
--- comment @ flag_mutex.go:32  [plausible/high]
Two flags set within the same group are no longer rejected
The old implementation scanned every flag in every group sequentially and returned an error as soon as a second set flag was seen, including when both set flags belonged to the same group (e.g. `--i` and `--s` inside group 0). The new code breaks out of the first loop on the first set flag and never re-scans that group, and the second loop starts at `i+1` (line 44), so any second set flag inside the *same* group is silently accepted. Mutual exclusivity is now only enforced across group boundaries, a regression from the previous behaviour.
Scenario: Build a MutuallyExclusiveFlags with one group containing two flags (e.g. Int64Flag `i` and StringFlag `s`) and run the command with `--i 10 --s x`. Old code returned `*mutuallyExclusiveGroup` ('option i cannot be set along with option s'); new code returns nil and the command runs.
--- diff excerpt
      - 				}
      - 				e.flag1Name = f.Names()[0]
   22 + 	// First, find the index of the group were the flag was set
   23 + 	// (if it exists.)
   24 + 	var i int
   25 + 	var oneSet bool
   26 + 
   27 + flagGroupLoop:
   28 + 	for ; i < len(grp.Flags); i++ {
   29 + 		group := grp.Flags[i]
   30 + 
   31 + 		// For each flag inside this group, check if it's set.
   32 + 		for _, flg := range group {
   33 + 			if flg.IsSet() {
   34 + 				e.flag1Name = flg.Names()[0]
   35   				oneSet = true
      - 				break
   36 + 				break flagGroupLoop
   37   			}
      - 			if oneSet {
      - 				break
   38 + 		}
   39 + 	}
   40 + 

```
- [ ] real
- [x] not real
Reason: The old loop also broke out of a group after its first set flag and only checked later groups, so two flags in the same group were never rejected; per the struct doc ('[ --foo | [ --bar ... --darth ... ] ]'), flags in one group are meant to be combinable.

<!-- key: js-yargs-66f12c8-d|index.js|427|24962260 -->
```

==============================================================================
js-yargs-66f12c8-d [bug] yargs/yargs  ground truth: lib/minimist.js:[52, 53]
Original commit message (hidden from the reviewer): Fix a couple of bad interactions between aliases and defaults
--- comment @ index.js:434  [confirmed/high]
Strict mode flags options defined only via default/boolean/string/count as unknown
The strict-mode allowlist checks only descriptions, demanded keys, and aliases. Options defined via self.default(), self.boolean(), self.string(), or self.count() (without a describe) are legitimate but will be rejected as unknown. Example: yargs.strict().boolean('b').parse('--b') produces argv.b === true, and since descriptions, demanded, and aliases don't contain 'b', fail('Unknown argument: b') fires on a fully valid call. Same for yargs.strict().default('x', 1).parse([]) — argv.x === 1 from the default is reported unknown.
Scenario: const y = require('yargs'); const argv = y(['--b']).strict().boolean('b').argv; — currently the process fails with 'Unknown argument: b'; it should parse successfully.
--- diff excerpt
  422 +                 options.alias[key].forEach(function (alias) {
  423 +                     aliases[alias] = key;
  424 +                 });
  425 +             });
  426 + 
  427 +             Object.keys(argv).forEach(function (key) {
  428 +                 if (key !== "$0" && key !== "_" &&
  429 +                     !descriptions.hasOwnProperty(key) &&
  430 +                     !demanded.hasOwnProperty(key) &&
  431 +                     !aliases.hasOwnProperty(key)) {
  432 +                     unknown.push(key);
  433 +                 }
  434 +             });
  435 + 
  436 +             if (unknown.length == 1) {
  437 +                 fail("Unknown argument: " + unknown[0]);
  438 +             }
  439 +             else if (unknown.length > 1) {
  440 +                 fail("Unknown arguments: " + unknown.join(", "));
  441 +             }
  442 +         }
  443 + 
  444           checks.forEach(function (f) {
  445               try {

```
- [ ] real
- [x] not real
Reason: Strict mode at this point is defined (and documented in yargs) as rejecting any key that is not demanded, described or aliased; boolean/default without describe being flagged follows that stated design rather than being a defect.

<!-- key: go-chi-188a167-d|context.go|126|5bf68d9a -->
```

==============================================================================
go-chi-188a167-d [bug] go-chi/chi  ground truth: middleware/recoverer.go:[127, 128, 129, 130, 131, 135, 136, 137]
Original commit message (hidden from the reviewer): Fix middleware.Recoverer under Go 1.17+ (#633)
--- comment @ context.go:126  [confirmed/medium]
RoutePattern strips the trailing slash from routes that legitimately end in "/"
The unconditional `strings.TrimSuffix(routePattern, "/")` changes the return value for any route whose real pattern ends in a slash, not just the wildcard-artifact cases this PR targets. E.g. a Context whose RoutePatterns is ["/ping/"] (route registered as `r.Get("/ping/", h)`, or an index handler for a mounted subrouter `r.Mount("/accounts/{accountID}", subRoutes)` where the inner route is `subRoutes.Get("/", h)` producing pattern "/accounts/{accountID}/") now returns "/ping" / "/accounts/{accountID}" instead of the pattern with the trailing slash. A caller that compares or logs the exact pattern (or the fileserver example that trims "/*" and expects the pattern shape) sees a different string than the route was registered with. Failing scenario: RoutePatterns = []string{"/ping/"} → old code returned "/ping/", new code returns "/ping"; for RoutePatterns = []string{"/"} it returns "" (empty string). If the intent is only to remove the double-slash left by mounted wildcards ("/\
Scenario: Set x.RoutePatterns = []string{"/ping/"}; x.RoutePattern() returns "/ping" instead of "/ping/"; with []string{"/"} it returns "".
--- diff excerpt
### context.go
@@ -121,7 +121,10 @@ func (x *Context) URLParam(key string) string {
  121   //   }
  122   func (x *Context) RoutePattern() string {
  123   	routePattern := strings.Join(x.RoutePatterns, "")
      - 	return replaceWildcards(routePattern)
  124 + 	routePattern = replaceWildcards(routePattern)
  125 + 	routePattern = strings.TrimSuffix(routePattern, "//")
  126 + 	routePattern = strings.TrimSuffix(routePattern, "/")
  127 + 	return routePattern
  128   }
  129   
  130   // replaceWildcards takes a route pattern and recursively replaces all
@@ -130,7 +133,6 @@ func replaceWildcards(p string) string {
  133   	if strings.Contains(p, "/*/") {
  134   		return replaceWildcards(strings.Replace(p, "/*/", "/", -1))
  135   	}
      - 
  136   	return p
  137   }

```
- [x] real
- [ ] not real
Reason: RoutePattern (context.go:122-128) unconditionally trims a trailing '/', so a root route's pattern "/" becomes ""; upstream later added an `if routePattern != "/"` guard (commit f4ab9b1, fix #846).
