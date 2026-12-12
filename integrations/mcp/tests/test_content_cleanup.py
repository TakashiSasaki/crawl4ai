"""Content-preserving URL cleanup and selector Markdown contracts.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
import unittest
from urllib.parse import quote
from bs4 import BeautifulSoup

from content_cleanup import clean_markdown, clean_url, block_markdown
import test_agent_features as fixtures


class CleanupTests(unittest.TestCase):
    def test_product_identifiers_and_unknown_parameters_are_retained(self):
        self.assertEqual(clean_url('https://www.amazon.co.jp/dp/B0BWL59XLF?tag=affiliate&th=1&psc=1&sku=123'),
                         'https://www.amazon.co.jp/dp/B0BWL59XLF?th=1&psc=1&sku=123')
        self.assertEqual(clean_url('https://example.org/item?id=123&utm_source=ads&fbclid=abc#specs'),
                         'https://example.org/item?id=123#specs')
        self.assertEqual(clean_url('https://amazon.co.jp.evil.test/item?tag=essential'),
                         'https://amazon.co.jp.evil.test/item?tag=essential')

    def test_known_signed_urls_are_unchanged(self):
        for signature in ('X-Amz-Signature','X-Goog-Signature','Signature','token'):
            url='https://download.example/file?utm_source=required&'+signature+'=signature'
            self.assertEqual(clean_url(url),url)

    def test_ad_redirects_unwrap_valid_destinations_and_unlink_opaque_links(self):
        target='https://www.amazon.co.jp/dp/B0BWL59XLF?th=1&tag=affiliate'
        self.assertEqual(clean_url('https://www.amazon.co.jp/sspa/click?spc=encrypted&url='+quote(target,safe='')),
                         'https://www.amazon.co.jp/dp/B0BWL59XLF?th=1')
        self.assertIsNone(clean_url('https://aax-fe.amazon-adsystem.com/x/c/'+'z'*2000))
        self.assertIsNone(clean_url('https://aax-fe.amazon.co.jp/x/c/'+'z'*2000+'?pd_rd_w=test'))
        self.assertIsNone(clean_url('https://www.amazon.co.jp/sspa/click?url=javascript%3Aalert(1)'))

    def test_markdown_code_tables_and_readable_labels_survive(self):
        code='https://example.org/?utm_source=code'
        text=('# Product\n\n[Buy](https://example.org/item?id=16&utm_source=ads)\n\n'
              '[Sponsored product](https://aax-fe.amazon-adsystem.com/x/c/'+'x'*1500+')\n\n'
              '| Capacity | RPM |\n| --- | ---: |\n| 16 TB | 7200 |\n\n'
              '`'+code+'`\n\n```python\nurl = "'+code+'"\n```\n')
        cleaned,info=clean_markdown(text)
        self.assertIn('[Buy](https://example.org/item?id=16)',cleaned)
        self.assertIn('Sponsored product',cleaned)
        self.assertNotIn('amazon-adsystem.com',cleaned)
        self.assertIn('16 TB',cleaned);self.assertIn('---:',cleaned)
        self.assertEqual(cleaned.count(code),2)
        self.assertGreater(info['characters_saved'],1400)

    def test_reference_and_bare_links_do_not_keep_old_tracking_definitions(self):
        text='[Product][p]\n\n[p]: https://example.org/product?utm_source=ads\n\nhttps://example.org/item?id=3&utm_source=ads\n'
        cleaned,info=clean_markdown(text)
        self.assertNotIn('utm_source',cleaned)
        self.assertIn('https://example.org/product',cleaned)
        self.assertIn('id=3',cleaned)
        self.assertEqual(info['tracking_urls_changed'],2)

    def test_no_changes_return_original_markdown_exactly(self):
        text='Title\n=====\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n[Product](https://example.org/item?id=16)\n'
        self.assertEqual(clean_markdown(text)[0],text)

    def test_html_block_keeps_tables_links_and_discards_script_contents(self):
        node=BeautifulSoup('<article><h2>Product</h2><a href="../item">Buy</a><table><tr><th>Capacity</th></tr><tr><td>16 TB</td></tr></table><script>secret_script()</script></article>','html.parser').article
        result=block_markdown(node,'https://example.org/news/page')
        self.assertIn('## Product',result)
        self.assertIn('https://example.org/item',result)
        self.assertIn('| Capacity |',result)
        self.assertIn('16 TB',result)
        self.assertNotIn('secret_script',result)


class CleanupIntegrationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.AgentFeatureTests.asyncSetUp
    asyncTearDown=fixtures.AgentFeatureTests.asyncTearDown
    facade=fixtures.AgentFeatureTests.facade

    async def test_opt_in_cleanup_retains_original_document_and_default_response(self):
        self.backend.markdown='# Product\n\n[Buy](https://example.org/item?id=16&utm_source=ads)\n\n[Sponsored](https://aax-fe.amazon-adsystem.com/x/c/'+'x'*1000+')\n'
        async with self.facade() as (session,_):
            original=(await session.call_tool('md',{'url':'https://fixture.example/'})).structuredContent
            self.assertIn('utm_source',original['content'])
            cleaned=(await session.call_tool('md',{'url':'https://fixture.example/','strip_tracking_urls':True})).structuredContent
            self.assertNotIn('utm_source',cleaned['content'])
            self.assertEqual(cleaned['original_document_id'],original['document_id'])
            self.assertGreater(cleaned['cleanup']['characters_saved'],900)
            stored=(await session.call_tool('read_document',{'document_id':original['document_id']})).structuredContent
            self.assertEqual(stored['content'],self.backend.markdown)

    async def test_selector_markdown_supports_cleanup_and_keeps_legacy_text(self):
        self.backend.html='<html><body><article><h2>Product</h2><a href="/item?utm_source=ads">Buy</a><table><tr><th>Size</th></tr><tr><td>16 TB</td></tr></table></article></body></html>'
        async with self.facade() as (session,_):
            response=await session.call_tool('extract_by_selector',{'url':'https://fixture.example/','css_selector':'article','output_format':'markdown','strip_tracking_urls':True})
            self.assertFalse(response.isError)
            item=response.structuredContent['items'][0]
            self.assertIn('## Product',item)
            self.assertIn('[Buy](https://fixture.example/item)',item)
            self.assertIn('16 TB',item)
            self.assertEqual(response.structuredContent['output_format'],'markdown')
            legacy=(await session.call_tool('extract_by_selector',{'url':'https://fixture.example/','css_selector':'article'})).structuredContent
            self.assertNotIn('##',legacy['items'][0])

    async def test_incompatible_selector_modes_fail_before_fetch(self):
        async with self.facade() as (session,_):
            for options in ({'output_format':'markdown','attributes':['text']},
                            {'output_format':'markdown','attribute':'href'},
                            {'output_format':'markdown','include_html':True},
                            {'strip_tracking_urls':True}):
                result=await session.call_tool('extract_by_selector',{'url':'https://fixture.example/','css_selector':'a',**options})
                self.assertTrue(result.isError)
