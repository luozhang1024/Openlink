"""Offline regression checks. Uses synthetic credentials only; never connects to boards."""
import importlib.util
from pathlib import Path
import subprocess
import unittest

SCRIPT = Path(__file__).with_name('openlink-eds-import.py')
spec = importlib.util.spec_from_file_location('eds_patch', SCRIPT)
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)


class EdsImportTests(unittest.TestCase):
    def test_guarded_frontend_replacement(self):
        source = '''function Lo(x){return `ccswitch://v1/import?${x}`}const Oo={};
        const a=l(t)("keys.importToCcSwitch");
        const b=l(t)(Ee.value?"keys.ccsClientSelect.transportTitle":"keys.ccsClientSelect.title");
        const c=l(t)("keys.ccsClientSelect.description");
        try {window.open(xe,"_self"),setTimeout(()=>{document.hasFocus()&&M.showError(t("keys.ccSwitchNotInstalled"))},100)}
        catch {M.showError(t("keys.ccSwitchNotInstalled"))}
        if(a==="antigravity"||a==="openai"){qe.value=s;return}Pt(s,a==="gemini"?"gemini":"claude")
        '''
        result = patch.patch_asset(source)
        self.assertIn('导入到 EDS', result)
        self.assertIn('buildEdsImport({...t,name:x.providerName,apiKey:x.apiKey,transport:x.clientType==="codex-websocket"?"websocket":"http"})', result)
        self.assertIn('if(a==="antigravity"||a==="openai"){qe.value=s;return}', result)
        self.assertIn('导入 EDS：选择 Codex 连接方式', result)
        self.assertIn('选择 Codex HTTP 或 WebSocket 传输方式。', result)
        self.assertNotIn('ccswitch://', result)
        self.assertNotIn('setTimeout', result)
        with self.assertRaises(ValueError):
            patch.patch_asset(result)
        with self.assertRaises(ValueError):
            patch.patch_asset(source.replace('const Oo=', 'const changed='))

    def test_builder_only_sends_safe_fields_with_exact_escaping(self):
        source = SCRIPT.with_name('openlink-eds-link.js').read_text(encoding='utf-8')
        assertions = r'''
const assert=require('node:assert/strict');
const provider={app:'codex',name:'中文 & Openlink',endpoint:'https://example.test/v1',apiKey:'synthetic+key&123',model:'test-model',usageScript:'NEVER_EXECUTE'};
const url=new URL(buildEdsImport(provider));
assert.equal(url.protocol,'eds:');assert.equal(url.hostname,'v1');assert.equal(url.pathname,'/import');
assert.equal(url.searchParams.get('apiKey'),provider.apiKey);assert.equal(url.searchParams.get('name'),provider.name);
assert.equal(url.searchParams.size,7);assert.equal(url.searchParams.has('usageScript'),false);
assert.equal(url.searchParams.get('transport'),'http');
provider.transport='websocket';
assert.equal(buildEdsImport(provider).includes('transport=websocket'),true);
assert.throws(()=>buildEdsImport({...provider,apiKey:'x'.repeat(16000)}));
'''
        subprocess.run(['node', '-e', source + assertions], check=True, capture_output=True)


if __name__ == '__main__':
    unittest.main()
