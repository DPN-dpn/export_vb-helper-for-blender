import re
from . import special_compat


def _hsr_resource_cs(op, order, sections):
    """
    - order: 섹션명 리스트
    - sections: {name: [lines]}
    Resource로 시작하는 섹션 중 내부에 "type = StructuredBuffer"가 있으면 해당 섹션만 제거.
    """
    type_struct_re = re.compile(r"^\s*type\s*=\s*StructuredBuffer\b", re.IGNORECASE)

    removed = []
    for sec_name in list(order):
        if not sec_name.startswith("Resource"):
            continue
        lines = sections.get(sec_name, []) or []
        if any(type_struct_re.match(l) for l in lines if l):
            removed.append(sec_name)
            sections.pop(sec_name, None)

    if removed:
        new_order = [nm for nm in order if nm not in removed]
        order = new_order
        op.report(
            {"INFO"},
            f"CS 리소스 섹션 제거 완료: 제거된 섹션 {len(removed)}개 - {', '.join(removed)}",
        )

    return order, sections


def _replace_relational_logic(op, order, sections):
    """
    섹션 내부의 비교 연산자 치환:
    - A != B -> (A > B || A < B)
    - A >= B -> (A > B || A == B)
    - A <= B -> (A < B || A == B)

    인용부("...")와 주석(선행 ';') 내의 내용은 변경하지 않습니다.
    """
    pattern_ne = re.compile(r"(\S+)\s*!=\s*(\S+)")
    pattern_ge = re.compile(r"(\S+)\s*>=\s*(\S+)")
    pattern_le = re.compile(r"(\S+)\s*<=\s*(\S+)")

    def _outside_quotes(s, pos):
        return (s.count('"', 0, pos) % 2 == 0) and (s.count("'", 0, pos) % 2 == 0)

    def _safe_replace(pattern, text, repl_func):
        last = 0
        out = []
        count = 0
        for m in pattern.finditer(text):
            if not _outside_quotes(text, m.start()):
                continue
            out.append(text[last : m.start()])
            out.append(repl_func(m))
            last = m.end()
            count += 1
        out.append(text[last:])
        return "".join(out), count

    total_ne = total_ge = total_le = 0
    new_sections = {}

    for sec_name, lines in sections.items():
        if not lines:
            new_sections[sec_name] = lines
            continue

        updated_lines = []
        for line in lines:
            ln = line

            # 주석 라인은 변경하지 않음
            if ln.strip().startswith(";"):
                updated_lines.append(ln)
                continue

            # 순서: >=, <=, != (중첩 방지 및 가독성)
            ln, cge = _safe_replace(
                pattern_ge,
                ln,
                lambda m: f"({m.group(1)} > {m.group(2)} || {m.group(1)} == {m.group(2)})",
            )
            ln, cle = _safe_replace(
                pattern_le,
                ln,
                lambda m: f"({m.group(1)} < {m.group(2)} || {m.group(1)} == {m.group(2)})",
            )
            ln, cne = _safe_replace(
                pattern_ne,
                ln,
                lambda m: f"({m.group(1)} > {m.group(2)} || {m.group(1)} < {m.group(2)})",
            )

            total_ge += cge
            total_le += cle
            total_ne += cne

            updated_lines.append(ln)

        new_sections[sec_name] = updated_lines

    if (total_ne + total_ge + total_le) > 0:
        sections = new_sections
        op.report(
            {"INFO"},
            f"연산자 치환 완료: != {total_ne}개, >= {total_ge}개, <= {total_le}개",
        )

    return order, sections


def _reorder_resources_for_export_vb(op, order, sections):
    """
    export_vb.py는 'Position' 버퍼를 기준으로 딕셔너리를 초기화하므로,
    반드시 Position 관련 Resource 섹션이 Blend나 기타 버퍼 섹션보다 
    INI 상단에 먼저 나타나야 KeyError가 발생하지 않습니다.
    """
    resources = []
    others = []
    
    for sec in order:
        if sec.lower().startswith("resource"):
            resources.append(sec)
        else:
            others.append(sec)
            
    # resources 내부 정렬: ('position' > 'blend' > 'texcoord' > 기타),
    # 같은 버퍼 타입 내에서는 긴 섹션명 우선 (export_vb.py의 `if ids in text:` 부분 문자열 오매칭 방지,
    # 예: ResourceEldredaHairOrnamentPosition 이 ResourceEldredaHairPosition 보다 먼저 오도록)
    def sort_key(x):
        lower_x = x.lower()
        if "position" in lower_x:
            rank = 0
        elif "blend" in lower_x:
            rank = 1
        elif "texcoord" in lower_x:
            rank = 2
        else:
            rank = 3
        return (rank, -len(x))
            
    # 기존 순서(stable sort)를 최대한 유지하면서 키를 기준으로 정렬
    resources.sort(key=sort_key)
    
    # Constants 뒤에 넣기 위해
    final_order = []
    constants_added = False
    for sec in others:
        final_order.append(sec)
        if sec.lower() == "constants" and not constants_added:
            final_order.extend(resources)
            constants_added = True
            
    if not constants_added:
        final_order = resources + others
        
    if final_order != order:
        op.report({"INFO"}, "export_vb.py 호환성을 위해 Resource 섹션 순서를 재정렬했습니다.")
        
    return final_order, sections


def _sanitize_extra_equals(op, order, sections):
    """
    export_vb.py의 parse_ini.py는 '=='가 없는 줄을 line.split('=')로 파싱하므로
    한 줄에 '='가 2개 이상이면 ValueError가 발생합니다.
    - [Key*] 섹션의 key/back 바인딩 값 '=' → 'VK_OEM_PLUS' 치환 (3DMigoto 표준 키코드)
    - 그 외 '=='가 없는 줄의 인라인 주석(';') 안에 '='가 포함된 경우 주석 제거
    """
    key_eq_re = re.compile(r"(?<!\S)=(?!\S)")
    key_fixed = 0
    comment_stripped = 0

    def _find_comment_start(s):
        in_single = False
        in_double = False
        for idx, ch in enumerate(s):
            if ch == "'" and not in_double:
                in_single = not in_single
            elif ch == '"' and not in_single:
                in_double = not in_double
            elif ch == ";" and not in_single and not in_double:
                return idx
        return -1

    new_sections = {}
    for sec_name, lines in sections.items():
        if not lines:
            new_sections[sec_name] = lines
            continue

        is_key_sec = sec_name.lower().startswith("key")
        updated = []
        for ln in lines:
            stripped = ln.strip()
            if not stripped or stripped.startswith(";"):
                updated.append(ln)
                continue

            cur = ln

            # 1) [Key*] 섹션의 key = = / back = = → VK_OEM_PLUS
            if is_key_sec and "=" in cur:
                lhs, rhs = cur.split("=", 1)
                if lhs.strip().lower() in ("key", "back"):
                    semi = _find_comment_start(rhs)
                    rhs_code = rhs[:semi] if semi != -1 else rhs
                    rhs_comment = rhs[semi:] if semi != -1 else ""
                    new_rhs_code, cnt = key_eq_re.subn("VK_OEM_PLUS", rhs_code)
                    if cnt > 0:
                        cur = f"{lhs}={new_rhs_code}{rhs_comment}"
                        key_fixed += cnt

            # 2) '=='가 없는데 '='가 2개 이상인 줄의 인라인 주석 제거
            if "==" not in cur and cur.count("=") > 1:
                semi = _find_comment_start(cur)
                if semi != -1:
                    cur = cur[:semi].rstrip()
                    comment_stripped += 1

            updated.append(cur)

        new_sections[sec_name] = updated

    if key_fixed or comment_stripped:
        sections = new_sections
        op.report(
            {"INFO"},
            f"export_vb 호환 '=' 전처리 완료: 키 바인딩 {key_fixed}개, 인라인 주석 {comment_stripped}개",
        )

    return order, sections


def reorder_resources_for_export_vb(op, ini_contents):
    """replacer 치환 완료 후 최종 섹션명 기준으로 Resource 순서를 Position 선행으로 재정렬합니다."""
    if not ini_contents:
        return ini_contents
    order = list(ini_contents.get("order", []) or [])
    sections = ini_contents.get("sections", {}) or {}
    order, sections = _reorder_resources_for_export_vb(op, order, sections)
    ini_contents["order"] = order
    ini_contents["sections"] = sections
    return ini_contents


def preprocess_ini(op, ini_contents):
    if not ini_contents:
        op.report({"INFO"}, "전처리할 ini_contents가 없습니다")
        return ini_contents

    order = list(ini_contents.get("order", []) or [])
    sections = ini_contents.get("sections", {}) or {}

    # 붕스용 CS 리소스 섹션
    order, sections = _hsr_resource_cs(op, order, sections)

    # 특수 포맷 호환(CS 스키닝): 버텍스 버퍼의 format = 제거
    order, sections = special_compat.strip_vb_format_for_export_vb(op, order, sections)

    # !=, >=, <= 연산자 치환
    order, sections = _replace_relational_logic(op, order, sections)

    # export_vb 호환성: key = = 및 인라인 주석 속 '=' 전처리
    order, sections = _sanitize_extra_equals(op, order, sections)

    ini_contents["order"] = order
    ini_contents["sections"] = sections

    return ini_contents
