"""
tests/test_runner_helpers.py —— 执行引擎里三个"纯函数"的单元测试。

【为什么单独给它们开一个文件】
    app/runner.py 里有三个下划线开头的内部函数：
        _parse_headers  → 把 JSON 字符串转成 dict
        _parse_body     → 决定请求体按 JSON 发还是按纯文本发
        _build_url      → 把相对路径拼上环境域名

    它们的特点：**纯函数** —— 给什么输入就返回什么输出，
    不碰网络、不碰数据库、没有副作用。

    纯函数是最好测的东西：不用造环境、不用起服务、一行 assert 就完事。
    这份文件跑完连 0.01 秒都用不到。

【一个常被争论的问题：该不该测下划线开头的私有函数？】
    一般来说不该 —— 私有函数是实现细节，改了它测试就该跟着改。

    但这三个是例外，理由有两个：
        1. 它们的分支特别多（坏 JSON、非 dict、GET 忽略 body……），
           如果全通过 execute_case 间接测，一个测试要模拟一堆 httpx 行为，
           失败时很难判断"到底是 URL 拼错了还是断言逻辑错了"。
        2. 它们的错误后果很隐蔽。
           headers 解析错了 → 请求发出去但少了认证头 → 服务器返回 401，
           你看到的是一句"状态码不符"，根本想不到是解析的问题。

    所以这里直接对它们下断言，出问题时能一眼指到具体函数。
"""

from app.runner import _build_url, _parse_body, _parse_headers

# ============================================================
# 一、_parse_headers：JSON 字符串 → dict
# ============================================================


def test_parse_headers_normal():
    """正常 JSON 对象，原样转成 dict。"""
    assert _parse_headers('{"Content-Type": "application/json"}') == {
        "Content-Type": "application/json"
    }


def test_parse_headers_empty_inputs():
    """
    空字符串、纯空格、None 都返回空 dict。

    【为什么要单独测 None】
        环境和用例的 headers 字段在数据库里有默认值 "{}"，
        但接口层允许传 None（比如 PATCH 时显式改成了 null）。
        如果这里不接住 None，json.loads(None) 会抛 TypeError。
        虽然外层有兜底，但那等于每次都走异常分支，慢且脏。
    """
    assert _parse_headers("") == {}
    assert _parse_headers("   ") == {}
    assert _parse_headers(None) == {}


def test_parse_headers_bad_json_degrades_silently():
    """
    坏 JSON 不报错，静默返回空 dict。

    【这是本文件最重要的一条】
        用户在界面上手写请求头，少个引号、多个逗号是常态：
            {"Authorization": "Bearer xxx"      ← 少了右括号
        如果这里抛异常，整次执行就崩了，用户只会看到"执行失败"，
        根本不知道是自己少打了个括号。

        设计选择是"宁可少带一个头继续跑，也不要整次挂掉"。
        代价是：请求会以"缺认证头"的形式发出去，
        服务器回 401，用户看到的是"状态码不符：期望 200，实际 401"，
        排查时需要自己意识到"哦可能是我 headers 写坏了"。

        这条测试把这个"静默降级"的行为钉死了。
        将来如果想改成"执行时直接报错提示 headers 格式不对"，
        一改实现这条测试就会红，提醒改动者：这是个有意的设计决定，
        改之前得想清楚对已有用例的影响。
    """
    assert _parse_headers('{"Authorization": "Bearer xxx"') == {}
    assert _parse_headers("这不是json") == {}


def test_parse_headers_non_dict_degrades():
    """
    JSON 合法但顶层不是对象（是数组、字符串、数字），也返回空 dict。

    HTTP 请求头必须是一组键值对，传个 ["a","b"] 进来没法用。
    与其硬转，不如当没传。
    """
    assert _parse_headers('["a", "b"]') == {}
    assert _parse_headers('"just a string"') == {}
    assert _parse_headers("123") == {}


def test_parse_headers_values_converted_to_str():
    """
    所有值都强制转成字符串。

    【为什么需要这一步】
        用户可能写 {"X-Retry": 3}（数字没加引号），JSON 解析出来是 int 3。
        而 HTTP 头只能是字符串，httpx 拿到 int 会直接抛 TypeError。
        这里统一 str() 一下，把问题挡在执行之前。

        注意结果里是 "3"（字符串），不是 3（数字）——
        这条断言用的就是字符串，别看错。
    """
    result = _parse_headers('{"X-Retry": 3, "X-Enabled": true}')

    assert result == {"X-Retry": "3", "X-Enabled": "True"}
    # 再单独确认类型，防止有人把 str() 优化掉
    assert all(isinstance(v, str) for v in result.values())


# ============================================================
# 二、_parse_body：决定请求体怎么发
# ============================================================


def test_parse_body_json_object():
    """合法 JSON 对象 → 返回 dict，后面会用 json= 发。"""
    assert _parse_body('{"username": "admin"}', "POST") == {"username": "admin"}


def test_parse_body_json_array():
    """
    顶层是数组也算合法 JSON，同样返回 list。

    批量接口经常接收一个数组：[{...}, {...}]
    """
    assert _parse_body('[{"id": 1}, {"id": 2}]', "POST") == [{"id": 1}, {"id": 2}]


def test_parse_body_plain_text():
    """
    不是 JSON 的字符串 → 原样返回，后面会用 content= 发。

    【为什么需要这个分支】
        有些接口收的是表单、XML、或者自定义格式，不是 JSON。
        如果一律强制 JSON，这类接口根本没法测。
        "能解析成 JSON 就按 JSON 发，不能就当纯文本发"，
        是覆盖面最广的默认行为。
    """
    assert _parse_body("name=admin&pwd=123", "POST") == "name=admin&pwd=123"
    assert _parse_body("<xml>hello</xml>", "POST") == "<xml>hello</xml>"


def test_parse_body_ignored_for_get_delete_head():
    """
    GET / DELETE / HEAD 就算写了 body 也一律忽略，返回 None。

    【HTTP 规范层面的原因】
        这三个方法按语义"不应该携带请求体"。
        有些服务器收到 GET 带 body 会直接 400 或者行为诡异。

        实际场景里这个坑很常见：
        用户复制了一条 POST 用例改成 GET，忘了清空 body 字段，
        结果请求带着一个 body 发出去，服务器报错，用户一脸问号。
        这里主动忽略，把这个坑填掉。
    """
    assert _parse_body('{"a": 1}', "GET") is None
    assert _parse_body('{"a": 1}', "DELETE") is None
    assert _parse_body('{"a": 1}', "HEAD") is None


def test_parse_body_put_and_patch_kept():
    """PUT / PATCH 是带 body 的方法，要正常解析。"""
    assert _parse_body('{"a": 1}', "PUT") == {"a": 1}
    assert _parse_body('{"a": 1}', "PATCH") == {"a": 1}


def test_parse_body_empty_returns_none():
    """空 body 返回 None，表示"不发送请求体"。"""
    assert _parse_body("", "POST") is None
    assert _parse_body("   ", "POST") is None
    assert _parse_body(None, "POST") is None


# ============================================================
# 三、_build_url：相对路径 + 环境域名 → 完整地址
# ============================================================


def test_build_url_full_url_ignores_base_url():
    """
    用例写的是完整地址时，环境对它不生效。

    【为什么这样设计】
        有时候某条用例就是要固定打外部接口（比如校验第三方服务是否存活），
        不应该因为切了环境就跟着变。写完整地址 = "我不受环境影响"，
        这是给用户的一个明确开关。
    """
    url = "https://api.github.com/zen"

    assert _build_url(url, "http://127.0.0.1:8000") == url


def test_build_url_relative_with_base_url():
    """最常见的场景：用例写 /login，环境提供域名。"""
    assert _build_url("/login", "http://test.example.com") == "http://test.example.com/login"


def test_build_url_relative_without_leading_slash():
    """
    相对路径不带前导斜杠也能正确拼。

    拼的时候对两侧都做了 lstrip/rstrip，
    所以 "/login"、"login" 结果一样，不会拼出 "http://host//login"。
    """
    assert _build_url("login", "http://test.example.com") == "http://test.example.com/login"


def test_build_url_no_double_slash():
    """
    环境地址末尾带斜杠时，不能拼出双斜杠。

    【双斜杠为什么是问题】
        http://host//login 在多数服务器上能跑（nginx 会合并斜杠），
        但有些严格的网关会直接 404。
        更麻烦的是日志里看起来像笔误，排查时容易分心。

        base_url.rstrip("/") + "/" + url.lstrip("/") 这一行就是为此而写，
        这条测试防止有人把它简化成简单的字符串相加。
    """
    assert _build_url("/login", "http://test.example.com/") == "http://test.example.com/login"
    assert _build_url("login", "http://test.example.com/") == "http://test.example.com/login"


def test_build_url_placeholder():
    """
    支持 {base_url} 占位符。

    这是早期设计的写法，现在更推荐直接写相对路径，
    但为了避免破坏已存的用例，保留了兼容。
    """
    assert _build_url("{base_url}/login", "http://test.example.com") == "http://test.example.com/login"
    # 环境地址带尾斜杠时，占位替换后不能出现双斜杠
    assert _build_url("{base_url}/login", "http://test.example.com/") == "http://test.example.com/login"


def test_build_url_placeholder_without_base_url():
    """
    用了 {base_url} 占位但没配环境时，原样返回。

    【为什么不干脆报个清楚的错】
        执行器的原则是"永远返回结果，不抛异常"。
        这里原样返回，httpx 就会因为地址不合法抛异常，
        那个异常会被 execute_case 接住，写成
        error="UnsupportedProtocol"、reason="请求失败：..."，
        用户能在执行记录里看到，知道自己缺了环境。

        如果这里自己抛个自定义错误，反而多一条特殊处理路径。
    """
    assert _build_url("{base_url}/login", None) == "{base_url}/login"


def test_build_url_relative_without_base_url():
    """
    相对路径且没环境时，原样返回 "/login"。

    这是"忘了配环境"的典型场景。
    httpx 会报 UnsupportedProtocol（地址缺协议），
    这个错误如实写进执行记录 —— 比静默失败强得多。
    """
    assert _build_url("/login", None) == "/login"


def test_build_url_strips_whitespace():
    """
    地址两侧的空格会被去掉。

    从别的文档里复制 URL 时，前后带空格或换行非常常见。
    httpx 对带空格的地址会报错，预处理一下能省掉一批莫名其妙的失败。
    """
    assert _build_url("  /login  ", "http://test.example.com") == "http://test.example.com/login"
    assert _build_url("  https://a.com/x  ", None) == "https://a.com/x"