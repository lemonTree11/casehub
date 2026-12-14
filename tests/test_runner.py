"""
tests/test_runner.py —— 执行引擎 execute_case 的集成测试（用替身替代 httpx）。

【和前三个测试文件的根本区别】
    test_projects / test_cases 测的是接口：通过 TestClient 发请求，走完整链路。
    这里测的是**纯函数** execute_case：它不发真实网络请求。

【为什么不能发真实请求】
    测试要满足三个条件，真实网络全都不满足：
        1. 快         —— 真实请求至少几十毫秒，几十个测试就是几十秒
        2. 确定      —— 外部服务今天挂了，测试就得跟着红
        3. 可造场景  —— 超时、连接失败这类情况，真实网络没法稳定制造

    解决办法是**打桩（stub）**：把 httpx.Client 换成一个假对象，
    让它不真的发请求，而是直接返回我们指定的响应，
    或者抛出我们指定的异常。

【这个手法叫什么】
    · 打桩 / stub  —— 用一个假的替身顶替真实依赖，返回预设结果
    · mock        —— 更进一步的替身，还会记录"被怎么调用过"（本文件也用了）
    · monkeypatch —— pytest 提供的工具，负责"临时替换 + 测试后自动还原"

    monkeypatch 的"自动还原"很关键：
        如果不还原，第一个测试把 httpx.Client 换掉了，
        后面所有测试都会用一个已经失效的替身，报一堆莫名其妙的错。
"""

from types import SimpleNamespace

import httpx
import pytest

from app import runner


# ============================================================
# 替身装备
# ============================================================
class FakeResponse:
    """假的 httpx.Response，只提供 execute_case 用到的两个属性。"""

    def __init__(self, status_code: int = 200, text: str = ""):
        self.status_code = status_code
        self.text = text


class FakeClient:
    """
    假的 httpx.Client。

    【为什么要做成一个类，而不是一个函数】
        因为 execute_case 的用法是：
            with httpx.Client(...) as client:
                response = client.request(...)

        它需要支持三件事：被调用（带参数）、被 with 管理、有 request 方法。
        只有类能同时满足这三样（__init__ / __enter__ / __exit__ / request）。

    【用类属性而不是实例属性存"这次返回什么"】
        因为 execute_case 内部 new 了一个 Client 实例，
        测试代码拿不到那个实例，只能通过类属性间接控制。
        这也算是个小技巧：测试里先设置 FakeClient.response，再调用 execute_case。
    """

    # 下一次 request 返回什么
    response: FakeResponse = FakeResponse()
    # 如果设置了异常，request 就抛出来（用来模拟超时、连接失败）
    error: Exception | None = None
    # 记录 request 收到的参数（url / method / headers / json / content）
    captured: dict = {}
    # 记录 Client 初始化时的参数（timeout / follow_redirects）
    init_kwargs: dict = {}

    def __init__(self, **kwargs):
        FakeClient.init_kwargs = kwargs

    def __enter__(self):
        # with 语句进入时返回自己，这样后面的 client.request 才有得调
        return self

    def __exit__(self, exc_type, exc, tb):
        # 返回 False 表示"异常不吞，继续往上抛"
        return False

    def request(self, **kwargs):
        FakeClient.captured = kwargs
        if FakeClient.error is not None:
            raise FakeClient.error
        return FakeClient.response


@pytest.fixture
def fake_http(monkeypatch):
    """
    把 app.runner 里用到的 httpx.Client 换成 FakeClient。

    【注意这里替换的位置】
        写的是 runner.httpx，不是全局 httpx。
        因为 runner.py 里是 import httpx 之后用 httpx.Client，
        它引用的是同一个模块对象，所以替换模块属性就能生效。

        monkeypatch 会在测试结束后自动还原，测试之间互不干扰。

    【为什么只换 Client，不换整个 httpx 模块】
        execute_case 的异常兜底里还用了 httpx.TimeoutException 和 httpx.HTTPError。
        这些要保留真的，否则 isinstance/except 判断就失效了。
        只换掉"发请求"那一环，最小化改动面。
    """
    # 每个测试开始前重置替身状态，避免上一个测试的残留影响这一个
    FakeClient.response = FakeResponse()
    FakeClient.error = None
    FakeClient.captured = {}
    FakeClient.init_kwargs = {}

    monkeypatch.setattr(runner.httpx, "Client", FakeClient)
    return FakeClient


def _make_case(**overrides) -> SimpleNamespace:
    """
    造一个假 Case。

    【为什么用 SimpleNamespace 而不是真的 models.Case】
        execute_case 只读几个属性（method / url / headers / body / ...），
        并不关心对象是什么类。
        用 SimpleNamespace 造一个"长得像 Case 的东西"，
        既不用连数据库，也不用管 SQLAlchemy 那一堆状态。

        这就是"鸭子类型"的实际用途：
        会嘎嘎叫的就是鸭子，有那几个属性的就能当 Case 用。
        代码注释里 execute_case 的参数说明也写明了：
        "或任何有相同属性的对象，方便测试时造假数据"——指的就是这个。
    """
    defaults = dict(
        id=1,
        method="GET",
        url="http://example.com/ping",
        headers="{}",
        body="",
        expected_status=200,
        expected_body="",
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


# ============================================================
# 一、断言逻辑：过还是不过
# ============================================================
def test_pass_when_status_and_body_match(fake_http):
    """
    状态码对、响应体也含关键字 → 通过。

    这是"正常路径"。它存在的意义是：
        证明在一切正常时，结果确实是 passed=True，
        而不是"反正都返回 False，看起来也对"。、
    测试要先证明"能过"，再证明"会挂"，顺序不能反。
    """
    fake_http.response = FakeResponse(status_code=200, text='{"token": "abc123"}')

    outcome = runner.execute_case(_make_case(expected_body="token"))

    assert outcome["passed"] is True
    assert outcome["actual_status"] == 200
    assert outcome["reason"] == "全部断言通过"
    assert outcome["error"] is None


def test_fail_when_status_mismatch(fake_http):
    """期望 200，实际 404 → 不通过，reason 里要说清"期望多少、实际多少"。"""
    fake_http.response = FakeResponse(status_code=404, text="Not Found")

    outcome = runner.execute_case(_make_case(expected_status=200))

    assert outcome["passed"] is False
    assert outcome["actual_status"] == 404
    assert "状态码不符" in outcome["reason"]
    # reason 里两个数字都要在，否则用户看不出差在哪
    assert "200" in outcome["reason"] and "404" in outcome["reason"]


def test_fail_when_expected_body_missing(fake_http):
    """状态码对，但响应体里没有期望的关键字 → 不通过。"""
    fake_http.response = FakeResponse(status_code=200, text='{"error": "invalid password"}')

    outcome = runner.execute_case(_make_case(expected_body="token"))

    assert outcome["passed"] is False
    assert "响应体不含关键字" in outcome["reason"]


def test_empty_expected_body_skips_check(fake_http):
    """
    expected_body 留空 = 不校验响应体，只要状态码对就算通过。

    【为什么要允许留空】
        不是所有接口都值得校验响应内容。
        比如"删除某条数据"，返回 204 无内容，校验响应体毫无意义。
        留空作为"我只关心状态码"的开关，比强制填个占位符友好。
    """
    fake_http.response = FakeResponse(status_code=200, text="随便什么内容都行")

    outcome = runner.execute_case(_make_case(expected_body=""))

    assert outcome["passed"] is True


def test_multiple_problems_are_joined(fake_http):
    """
    状态码和响应体都不对时，reason 里两个问题都要出现，用"；"连接。

    【这条测的是"报错信息是否够用"】
        如果实现里只记了第一个问题，用户改完状态码再跑一次，
        才发现响应体也不对 —— 得跑两轮才能修好。
        一次把问题全列出来，能少一轮往返。
    """
    fake_http.response = FakeResponse(status_code=500, text="Internal Server Error")

    outcome = runner.execute_case(
        _make_case(expected_status=200, expected_body="ok")
    )

    assert outcome["passed"] is False
    assert "状态码不符" in outcome["reason"]
    assert "响应体不含关键字" in outcome["reason"]
    assert "；" in outcome["reason"]


# ============================================================
# 二、响应体截断
# ============================================================
def test_response_body_truncated(fake_http):
    """
    超长响应只保留前 2000 字。

    【为什么必须截断】
        一个返回 50MB 的接口，如果整段存进 executions 表：
            · 单条记录几 MB，几十条就把 SQLite 撑到几百 MB
            · 前端列表页一加载就卡死
            · 查一次历史记录要读几十 MB 磁盘

        2000 字足够看清 JSON 结构、错误信息、关键字段，
        再多对排查也没帮助。这是"够用就好"的取舍。
    """
    fake_http.response = FakeResponse(status_code=200, text="x" * 5000)

    outcome = runner.execute_case(_make_case())

    assert len(outcome["response_body"]) == runner.MAX_BODY_LENGTH == 2000


def test_short_response_not_truncated(fake_http):
    """短响应原样保留，不会被补空格或截断。"""
    fake_http.response = FakeResponse(status_code=200, text="short")

    outcome = runner.execute_case(_make_case())

    assert outcome["response_body"] == "short"


def test_none_text_treated_as_empty(fake_http):
    """
    响应体是 None 时当空字符串处理，不能崩。

    真实 httpx 的 .text 一般不会返回 None，
    但替身/自定义 Transport 有可能。执行器的原则是"什么都不能让它崩"。
    """
    fake_http.response = FakeResponse(status_code=200, text=None)

    outcome = runner.execute_case(_make_case())

    assert outcome["response_body"] == ""


# ============================================================
# 三、异常兜底（本文件最核心的部分）
# ============================================================
def test_timeout_returns_result_not_raises(fake_http):
    """
    超时时不抛异常，而是返回一个"失败了"的结果。

    【为什么这是执行器的第一原则】
        调用 execute_case 的是接口层（cases.py 的 execute_case_api）。
        如果它抛异常，FastAPI 会返回 500，用户看到的是"服务器内部错误"，
        而真实原因只是"被测接口慢了 10 秒"。
        用户完全无法从 500 里推断出这件事。

        返回结构化的结果，接口层才能把它存成一条执行记录，
        用户在执行历史里看到的是："请求超过 10 秒未响应"。
    """
    fake_http.error = httpx.ReadTimeout("simulated timeout")

    outcome = runner.execute_case(_make_case())

    assert outcome["passed"] is False
    # 注意这里是固定的 "TimeoutException"，不是异常的真实类名 "ReadTimeout"。
    # 【为什么统一成一个名字】
    #   httpx 的超时异常分得很细：ConnectTimeout（连不上）、ReadTimeout（等响应超时）、
    #   WriteTimeout（发不出去）、PoolTimeout（连接池满了）。
    #   但对用户来说这四种都只有一句话有用："这个接口太慢了"。
    #   细分反而要求用户去查文档才知道区别，不如统一成"超时"。
    #   如果哪天确实需要区分（比如排查是网络问题还是服务慢），
    #   把这一行改成 exc.__class__.__name__ 即可 —— 这条测试会提醒你改动的影响。
    assert outcome["error"] == "TimeoutException"
    assert "10" in outcome["reason"]          # 提示里带超时秒数
    # 超时时根本没拿到响应，状态码必须是 None，不能是 0 或 -1
    assert outcome["actual_status"] is None


def test_connect_error_returns_result(fake_http):
    """
    连不上服务器（服务没启动、端口不对、DNS 解析失败）也不抛异常。

    【这个场景你实际遇到过】
        用本地环境 http://127.0.0.1:8000，但服务没起 ——
        就是这条路径。正确答案是返回一条失败记录，
        error="ConnectError"，而不是让整个接口 500。
    """
    fake_http.error = httpx.ConnectError("connection refused")

    outcome = runner.execute_case(_make_case())

    assert outcome["passed"] is False
    assert outcome["error"] == "ConnectError"
    assert "请求失败" in outcome["reason"]


def test_unexpected_exception_returns_result(fake_http):
    """
    连想都想不到的异常也要接住 —— 最后一道网。

    【为什么会有这条 except Exception】
        前面的 except 只覆盖 httpx 自己的异常。
        但可能冒出别的：headers 里塞了个奇怪对象、
        url 是空字符串导致某个底层库报 ValueError……

        理论上"不可能发生"，但线上事故往往就是这类"不可能"。
        多一层兜底，代价是几行代码；少这一层，代价是接口 500。
    """
    fake_http.error = ValueError("something unexpected")

    outcome = runner.execute_case(_make_case())

    assert outcome["passed"] is False
    assert outcome["error"] == "ValueError"
    assert "执行异常" in outcome["reason"]


def test_elapsed_ms_recorded_on_error(fake_http):
    """
    失败时也要记录耗时。

    【为什么失败时的耗时也有价值】
        · 超时失败 → 耗时接近超时上限，说明是被测服务慢
        · 连接失败 → 耗时 0~几十毫秒，说明根本没连上（端口不通 / 服务没起）

        同样是"失败"，耗时能帮你立刻区分这两种完全不同的原因。
        如果只在成功时记耗时，这个信息就丢了。
    """
    fake_http.error = httpx.ConnectError("refused")

    outcome = runner.execute_case(_make_case())

    assert isinstance(outcome["elapsed_ms"], int)
    assert outcome["elapsed_ms"] >= 0


def test_result_structure_is_stable_on_error(fake_http):
    """
    无论成功还是失败，返回的字典结构必须完全一致（键一个不多一个不少）。

    【为什么这个契约很重要】
        接口层是照着固定的键去取值的：
            Execution(passed=outcome["passed"], error=outcome["error"], ...)
        如果失败时少了个键，接口层就 KeyError → 500。
        如果失败时多了个键，倒不至于崩，但说明结构不稳定。

        这条测试用 set 比较键集合，能一眼看出结构是否漂移。
    """
    fake_http.error = httpx.ReadTimeout("timeout")

    outcome = runner.execute_case(_make_case())

    assert set(outcome.keys()) == {
        "case_id",
        "passed",
        "expected_status",
        "actual_status",
        "elapsed_ms",
        "response_body",
        "error",
        "reason",
    }


# ============================================================
# 四、请求是怎么发出去的（用 captured 反查）
# ============================================================
def test_client_created_with_timeout_and_redirects(fake_http):
    """
    Client 初始化时要带超时和"跟随重定向"两个参数。

    【follow_redirects=True 为什么重要】
        不加的话，301/302 会被原样返回，状态码是 302。
        而用例期望的通常是 200，于是一堆正常接口被判失败。
        真实场景：http → https 跳转、登录后跳转首页、末尾斜杠重定向。
    """
    runner.execute_case(_make_case())

    assert fake_http.init_kwargs["timeout"] == runner.DEFAULT_TIMEOUT
    assert fake_http.init_kwargs["follow_redirects"] is True


def test_custom_timeout_is_used(fake_http):
    """显式传 timeout 时，要用传进来的值，而不是默认的 10 秒。"""
    runner.execute_case(_make_case(), timeout=2.5)

    assert fake_http.init_kwargs["timeout"] == 2.5


def test_json_body_sent_as_json(fake_http):
    """
    合法 JSON 的 body 通过 json= 参数发送。

    【json= 和 content= 的区别，很实际】
        用 json= 时 httpx 会自动把 dict 序列化，并加上
        Content-Type: application/json —— 这是大多数接口要的。
        用 content= 发字符串的话，得自己保证 Content-Type 对，
        否则服务器可能返回 415 Unsupported Media Type。
    """
    runner.execute_case(
        _make_case(method="POST", body='{"username": "admin"}')
    )

    assert fake_http.captured["json"] == {"username": "admin"}
    assert "content" not in fake_http.captured   # 两者不能同时出现


def test_text_body_sent_as_content(fake_http):
    """不是 JSON 的 body 通过 content=（原始字符串）发送。"""
    runner.execute_case(
        _make_case(method="POST", body="name=admin&pwd=123")
    )

    assert fake_http.captured["content"] == "name=admin&pwd=123"
    assert "json" not in fake_http.captured


def test_get_request_sends_no_body(fake_http):
    """GET 用例就算写了 body，实际请求里也不能带上。"""
    runner.execute_case(
        _make_case(method="GET", body='{"should": "be ignored"}')
    )

    assert "json" not in fake_http.captured
    assert "content" not in fake_http.captured


def test_method_is_uppercased(fake_http):
    """
    方法名统一转大写再发。

    【为什么需要】
        HTTP 方法虽然规范上区分大小写，但各家实现宽严不一。
        用户填了 "post"，有的服务器认、有的不认。
        统一转大写能把这类不确定性消掉。
    """
    runner.execute_case(_make_case(method="post", body="{}"))

    assert fake_http.captured["method"] == "POST"


def test_method_defaults_to_get(fake_http):
    """method 是 None 或空时，默认用 GET，不能崩。"""
    runner.execute_case(_make_case(method=None))

    assert fake_http.captured["method"] == "GET"


# ============================================================
# 五、请求头合并（环境和用例的优先级）
# ============================================================
def test_headers_merged_env_then_case(fake_http):
    """
    请求头两层合并：环境打底，用例覆盖同名项。

    【这条的优先级逻辑，是很多人会写反的地方】
        headers = _parse_headers(common_headers)   # 先放环境的
        headers.update(_parse_headers(case.headers))  # 再放用例的

        dict.update 是"后来的覆盖先来的"，
        所以用例的优先级更高 —— 这是符合直觉的：
        环境是"大家共用的默认值"，用例是"我这条特殊，要盖掉"。

        如果写反了（用例先、环境后），
        环境里的 Authorization 会把用例的顶掉，
        表现是"某条用例怎么都改不掉认证头"，非常难查。
    """
    runner.execute_case(
        _make_case(headers='{"X-Token": "case-value", "X-Only-Case": "yes"}'),
        common_headers='{"X-Token": "env-value", "X-Only-Env": "yes"}',
    )

    sent = fake_http.captured["headers"]

    assert sent["X-Token"] == "case-value"     # 用例赢了
    assert sent["X-Only-Env"] == "yes"         # 环境独有的保留
    assert sent["X-Only-Case"] == "yes"        # 用例独有的保留


def test_bad_env_headers_do_not_break_case_headers(fake_http):
    """
    环境请求头写坏了，不影响用例自己的头正常生效。

    【这是静默降级的另一个角度】
        环境头解析失败 → 空 dict → 合并时什么都没加。
        用例头照常生效。执行不会因此失败。
        如果这里实现得不好（比如异常没接住），
        一个环境配错就会让该环境下所有用例全挂。
    """
    runner.execute_case(
        _make_case(headers='{"X-Case": "ok"}'),
        common_headers="{这不是json",
    )

    assert fake_http.captured["headers"]["X-Case"] == "ok"


def test_default_user_agent_added(fake_http):
    """
    用户没写 User-Agent 时，自动补一个。

    【为什么需要】
        有些服务（尤其是带风控的）会拒绝没有 UA 的请求，
        或者把它当成爬虫直接 403。
        自动补一个能减少"莫名其妙 403"的情况。
    """
    runner.execute_case(_make_case(headers="{}"))

    assert fake_http.captured["headers"]["User-Agent"] == "CaseHub/0.1"


def test_user_agent_not_overridden(fake_http):
    """
    用户自己写了 User-Agent 就用用户的，不能被默认值盖掉。

    这也是 setdefault 和直接赋值 [] = 的区别。
    有些接口需要伪装成特定客户端才能访问。
    """
    runner.execute_case(_make_case(headers='{"User-Agent": "MyApp/2.0"}'))

    assert fake_http.captured["headers"]["User-Agent"] == "MyApp/2.0"


# ============================================================
# 六、URL 与环境
# ============================================================
def test_relative_url_gets_base_url(fake_http):
    """相对路径会拼上环境地址，实际发给 httpx 的是完整地址。"""
    runner.execute_case(_make_case(url="/login"), base_url="http://test.example.com")

    assert fake_http.captured["url"] == "http://test.example.com/login"


def test_full_url_ignored_by_base_url(fake_http):
    """完整地址不受环境影响。"""
    runner.execute_case(
        _make_case(url="https://api.github.com/zen"),
        base_url="http://test.example.com",
    )

    assert fake_http.captured["url"] == "https://api.github.com/zen"


# ============================================================
# 七、返回字段的正确性
# ============================================================
def test_case_id_and_expected_status_passed_through(fake_http):
    """
    case_id 和 expected_status 要原样带进结果。

    【为什么不能少】
        接口层是照着 case_id 把结果写进 executions 表的。
        这里传错或传丢，执行记录就会挂到别的用例下，
        或者期望状态码存成了默认值 —— 历史数据就全错了。
    """
    runner.execute_case(_make_case(id=42, expected_status=201))

    outcome = runner.execute_case(_make_case(id=42, expected_status=201))

    assert outcome["case_id"] == 42
    assert outcome["expected_status"] == 201


def test_case_without_id_gives_none(fake_http):
    """
    case 没有 id 属性时，case_id 返回 None 而不是崩。

    【什么时候会遇到】
        用例对象还没 commit（所以没有自增 id）就被拿去执行 ——
        目前流程里不会发生，但 getattr(case, "id", None) 这种写法
        本来就是为了容忍这种边界情况。
    """
    case = _make_case()
    del case.id      # 把 id 属性删掉，模拟"没有 id 的对象"

    outcome = runner.execute_case(case)

    assert outcome["case_id"] is None