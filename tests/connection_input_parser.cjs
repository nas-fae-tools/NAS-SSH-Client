'use strict';
const assert = require('node:assert/strict');
const {parse, connectionString} = require('../source/public/js/remote_decoder.js');
const code = Buffer.alloc(80, 251).toString('base64');
const json = '{"port":2222,"ip":"nas.example.test"}';
const direct = {kind:'direct',host:'nas.example.test',port:2222};
const remote = {kind:'remote',code};
const code2 = Buffer.alloc(80,252).toString('base64');
const chat = entries => entries.map((entry,i) => `${entry.sender || '测试联系人@微信@微信联系人'} 11/29 20:08:${String(i).padStart(2,'0')}\n${entry.body}`).join('\n\n');
let checks=0;
function equal(name, text, expected) {
  assert.deepEqual(parse(text), expected, name); checks++; console.log('PASS '+name);
}
equal('plain JSON',json,direct);
equal('host and port','nas.example.test:2222',direct);
equal('legacy space separated host and port','nas.example.test 2222',direct);
equal('alternate keys','{"hostname":"nas.example.test","ports":"2222"}',direct);
equal('IPv6','[2001:db8::1]:22',{kind:'direct',host:'2001:db8::1',port:22});
equal('remote code only',code,remote);
equal('code with a label','远程识别码：'+code,remote);
equal('URL-safe code',code.replace(/\+/g,'-').replace(/\//g,'_'),{kind:'remote',code:code.replace(/\+/g,'-').replace(/\//g,'_')});
equal('JSON followed by copied SSH credentials',json+'\n用户名：root\n密码：a  b', {...direct,username:'root',password:'a  b'});
equal('credentials before JSON','账号：root\n密码：a  b\n'+json,{...direct,username:'root',password:'a  b'});
equal('JSON with inline labeled credentials','账号:root 密码:a-b '+json,{...direct,username:'root',password:'a-b'});
equal('credentials before code','账号：root\n密码：a  b\n远程访问识别码：'+code,{...remote,username:'root',password:'a  b'});
equal('code before credentials',code+'\n用户名:root\n密码:a:#b@c=+', {...remote,username:'root',password:'a:#b@c=+'});
equal('inline labeled credentials and code','账号:root 密码:a-b 识别码:'+code,{...remote,username:'root',password:'a-b'});
equal('comma-separated labeled information','账号:root, 密码:a-b, 识别码:'+code,{...remote,username:'root',password:'a-b'});
equal('English fields','username:root\npassword:a-b\n'+code,{...remote,username:'root',password:'a-b'});
equal('NAS fields','NAS账号:root\nNAS密码:a-b\n'+code,{...remote,username:'root',password:'a-b'});
equal('three unlabelled lines','root\na  b\n'+code,{...remote,username:'root',password:'a  b'});
equal('unlabelled password resembling a host and port','root\nsecret:1234\n'+code,{...remote,username:'root',password:'secret:1234'});
equal('unlabelled password resembling a remote code','root\n'+Buffer.alloc(64,252).toString('base64')+'\n'+code,{...remote,username:'root',password:Buffer.alloc(64,252).toString('base64')});
equal('target first then unlabelled credentials',json+'\nroot\na  b',{...direct,username:'root',password:'a  b'});
equal('three tokens', 'root a-b '+code,{...remote,username:'root',password:'a-b'});
equal('three tokens with colon in password', 'root secret:1234 '+code,{...remote,username:'root',password:'secret:1234'});
equal('JSON with a code-like unlabelled password', json+'\nroot\n'+code,{...direct,username:'root',password:code});
equal('host port with credentials','nas.example.test:2222\n账号:root\n密码:a-b',{...direct,username:'root',password:'a-b'});
equal('wrapped code with credentials','账号:root\n密码:a-b\n'+code.slice(0,64)+'\n'+code.slice(64),{...remote,username:'root',password:'a-b'});
equal('JSON embedded credentials and braces in password',JSON.stringify({ip:'nas.example.test',port:2222,username:'root',password:'a{b} password:x'}),{...direct,username:'root',password:'a{b} password:x'});
equal('labeled password braces are not treated as a JSON object','密码:a{b}c\n账号:root\n'+json,{...direct,username:'root',password:'a{b}c'});
equal('empty','',{kind:'empty'});
equal('space-separated Chinese fields','账号 fixture-user\n密码 fixture-pass\n'+code,{...remote,username:'fixture-user',password:'fixture-pass'});
equal('joined Chinese password label','账号 fixture-user\n密码Fixture1234!\n'+code,{...remote,username:'fixture-user',password:'Fixture1234!'});
equal('joined Chinese username label','账号fixture-user\n密码Fixture1234!\n'+json,{...direct,username:'fixture-user',password:'Fixture1234!'});
equal('space-separated English labels','username fixture-user\npassword fixture-pass\n'+code,{...remote,username:'fixture-user',password:'fixture-pass'});
equal('equals-separated labels','账号=fixture-user\n密码=fixture-pass\n'+json,{...direct,username:'fixture-user',password:'fixture-pass'});
equal('space-separated NAS labels','NAS 账号 fixture-user\nNAS 密码 fixture-pass\n连接串 '+json,{...direct,username:'fixture-user',password:'fixture-pass'});
equal('joined password starting with punctuation','密码!a#:$=\\\n账号 fixture-user\n'+code,{...remote,username:'fixture-user',password:'!a#:$=\\'});
equal('password whitespace and punctuation preserved','账号 fixture-user\n密码 a  b:#@\\\n'+code,{...remote,username:'fixture-user',password:'a  b:#@\\'});
equal('missing colon inside password is literal','账号 fixture-user\n密码 abc 账号xyz password words\n'+code,{...remote,username:'fixture-user',password:'abc 账号xyz password words'});
equal('space-separated code label','远程识别码 '+code,remote);
equal('joined code label','识别码'+code,remote);
equal('WeChat separate messages without colons',chat([{body:code},{body:'账号 fixture-user'},{body:'密码Fixture1234!'}]),{...remote,username:'fixture-user',password:'Fixture1234!'});
equal('WeChat credentials before target',chat([{body:'密码Fixture1234!'},{body:'账号 fixture-user'},{body:json}]),{...direct,username:'fixture-user',password:'Fixture1234!'});
const splitChat = (parts, sender='T.@微信@微信联系人') => chat(parts.map(body=>({sender,body})));
const splitUser = 'qa314159', splitPass = 'Te7XbufG', splitResult = {...remote,username:splitUser,password:splitPass};
const splitRaw = splitChat([splitUser,splitPass,code]);
equal('WeChat three separate unlabeled messages',splitRaw,splitResult);
equal('WeChat three marked CRLF messages',splitRaw.split('\n').map((line,i,lines)=>i===lines.length-1?line:line+'\\').join('\r\n'),splitResult);
equal('WeChat split credentials then code with a separate Chinese note',splitChat([splitUser,splitPass,code+'  这种还没识别']),splitResult);
equal('WeChat split credentials after a code',splitChat([code,splitUser,splitPass]),splitResult);
equal('WeChat split password retains literal syntax',splitChat([splitUser,'x{7}\\!:#',code]),{...splitResult,password:'x{7}\\!:#'});
equal('WeChat split credentials with another sender interjecting',chat([{sender:'甲',body:splitUser},{sender:'乙',body:'收到，我看一下'},{sender:'甲',body:splitPass},{sender:'甲',body:code}]),splitResult);
equal('WeChat split across senders does not infer credentials',chat([{sender:'甲',body:splitUser},{sender:'乙',body:splitPass},{sender:'甲',body:code}]),remote);
equal('WeChat additional unlabeled token makes the pairing uncertain',splitChat(['earlier',splitUser,splitPass,code]),remote);
equal('WeChat conversation is not a split credential pair',splitChat(['hello','thanks',code]),remote);
equal('two code-shaped strings including annotated target must not auto-decrypt either',splitChat([splitUser,code2,code+'  这种还没识别']),{kind:'choice',choices:[{kind:'remote',code:code2,sender:'T.@微信@微信联系人'},{...remote,sender:'T.@微信@微信联系人'}],message:'检测到多组连接信息，请选择要填入的一组'});
equal('WeChat multiple split triples offer separate choices',splitRaw+'\n\n'+splitChat(['other123','Other45!',code2],'其他联系人'),{kind:'choice',choices:[{...splitResult,sender:'T.@微信@微信联系人'},{kind:'remote',code:code2,username:'other123',password:'Other45!',sender:'其他联系人'}],message:'检测到多组连接信息，请选择要填入的一组'});
equal('WeChat single message with three labeled lines',chat([{body:json+'\n账号 fixture-user\n密码Fixture1234!'}]),{...direct,username:'fixture-user',password:'Fixture1234!'});
equal('WeChat explanatory messages are not credentials',chat([{body:'这台设备请帮忙看一下'},{body:code},{body:'谢谢'}]),remote);
equal('WeChat other speakers ordinary replies are ignored',chat([{sender:'甲',body:code},{sender:'乙',body:'收到，我看一下'},{sender:'甲',body:'账号 fixture-user\n密码 FixturePass!'}]),{...remote,username:'fixture-user',password:'FixturePass!'});
equal('WeChat ordinary password backslash preserved',chat([{body:code},{body:'密码FixturePass!\\'},{body:'账号 fixture-user'}]),{...remote,username:'fixture-user',password:'FixturePass!\\'});
const marked = chat([{body:code},{body:'账号 fixture-user'},{body:'密码Fixture1234!'}]).split('\n').map((line,i,lines)=>i===lines.length-1?line:line+'\\').join('\n');
equal('WeChat Markdown hard-break export',marked,{...remote,username:'fixture-user',password:'Fixture1234!'});
const markedPassword = chat([{body:code},{body:'密码FixturePass!\\'},{body:'账号 fixture-user'}]).split('\n').map((line,i,lines)=>i===lines.length-1?line:line+'\\').join('\n');
equal('Markdown export retains actual password backslash',markedPassword,{...remote,username:'fixture-user',password:'FixturePass!\\'});
equal('WeChat trailing password backslash stays literal',chat([{body:code},{body:'账号 fixture-user'},{body:'密码FixturePass!\\'}]),{...remote,username:'fixture-user',password:'FixturePass!\\'});
equal('WeChat Windows CRLF',chat([{body:code},{body:'账号 fixture-user'},{body:'密码Fixture1234!'}]).replace(/\n/g,'\r\n'),{...remote,username:'fixture-user',password:'Fixture1234!'});
equal('WeChat full date and independent timestamps','测试联系人 2026-11-29 20:07:26\n'+code+'\n20:08:04\n账号 fixture-user\n2026/11/29 20:08:13\n密码Fixture1234!',{...remote,username:'fixture-user',password:'Fixture1234!'});
equal('WeChat wrapped code',chat([{body:code.slice(0,64)+'\n'+code.slice(64)},{body:'账号 fixture-user\n密码Fixture1234!'}]),{...remote,username:'fixture-user',password:'Fixture1234!'});
equal('WeChat base64-shaped password is not a target',chat([{body:code},{body:'账号 fixture-user'},{body:'密码'+code2}]),{...remote,username:'fixture-user',password:code2});
const choices = [
 {...remote,username:'first-user',password:'FirstPass!',sender:'甲'},
 {kind:'remote',code:code2,username:'second-user',password:'SecondPass!',sender:'乙'}
];
equal('WeChat multiple senders offer paired groups',chat([{sender:'甲',body:code},{sender:'乙',body:code2},{sender:'甲',body:'账号 first-user\n密码FirstPass!'},{sender:'乙',body:'账号 second-user\n密码SecondPass!'}]),{kind:'choice',choices,message:'检测到多组连接信息，请选择要填入的一组'});
equal('WeChat same sender multiple target-first groups',chat([{sender:'甲',body:code},{sender:'甲',body:'账号 first-user\n密码FirstPass!'},{sender:'甲',body:code2},{sender:'甲',body:'账号 second-user\n密码SecondPass!'}]),{kind:'choice',choices:[choices[0],{...choices[1],sender:'甲'}],message:'检测到多组连接信息，请选择要填入的一组'});
equal('WeChat repeated target shares one set of credentials',chat([{body:code},{body:'账号 fixture-user\n密码Fixture1234!'},{body:code}]),{...remote,username:'fixture-user',password:'Fixture1234!'});
equal('inline space labels with SSH code label','用户名 remote 密码 FixturePass! ssh识别码：'+code,{...remote,username:'remote',password:'FixturePass!'});
equal('inline joined labels with Chinese comma','帐号Fixture007，密码Fixture12345\n'+code,{...remote,username:'Fixture007',password:'Fixture12345'});
equal('code then a two-token credential line',code+'\ntest  FixturePass!',{...remote,username:'test',password:'FixturePass!'});
equal('bare credential message after code',chat([{body:code},{body:'ugreen 123456'}]),{...remote,username:'ugreen',password:'123456'});
for (const [name, gap] of [['NBSP','\u00a0'],['narrow NBSP','\u202f'],['full-width space','\u3000']]) {
 const copied = `CAISQ@微信@微信联系人${gap}12/5${gap}13:34:24\n${code}\n\nA流川枫(A流川枫)${gap}12/5${gap}13:34:43\n还需要一个管理员账号\n\nCAISQ@微信@微信联系人${gap}12/5${gap}13:36:50\nugreen${gap}123456`;
 equal('copied WeChat account/password with '+name,copied,{...remote,username:'ugreen',password:'123456'});
 equal('copied WeChat Markdown with '+name,copied.split('\n').map((line,i,lines)=>i===lines.length-1?line:line+'\\').join('\n'),{...remote,username:'ugreen',password:'123456'});
 equal('compact copied WeChat with '+name,copied.replace(/\n/g,''),{...remote,username:'ugreen',password:'123456'});
 equal('plain account/password separator with '+name,code+'\nugreen'+gap+'123456',{...remote,username:'ugreen',password:'123456'});
 equal('legacy host/port separator with '+name,'nas.example.test'+gap+'2222',direct);
}
equal('labeled password preserves nonbreaking spaces',chat([{body:code},{body:'账号 fixture-user\n密码 a\u00a0b\u202fc\u3000d'}]),{...remote,username:'fixture-user',password:'a\u00a0b\u202fc\u3000d'});
const customerReply = body => chat([{sender:'客户',body:code},{sender:'工程师',body:'还需要一个管理员账号'},{sender:'客户',body}]);
const customerAccess = {...remote,username:'fixture-user',password:'004200'};
for (const [name,body] of [
 ['note and exported HTML padding','fixture-user\u00a0004200   试试 &#x20;'],
 ['instruction before credentials','你用这个：fixture-user\u3000004200'],
 ['notes on both sides','管理员账号密码是：fixture-user 004200，您试一下。'],
 ['separate phrase before pair','麻烦用这个 fixture-user 004200 登录看看'],
 ['annotation in the same multi-line message','给您发一下\nfixture-user 004200 试试\n有问题联系我'],
 ['labeled conversational reply','账号是 fixture-user，密码是 004200，试试'],
]) equal('WeChat '+name,customerReply(body),customerAccess);
equal('explicit password with spaces and prose-like text stays literal',customerReply('账号：fixture-user\n密码：abc  试试 &amp;'),{...remote,username:'fixture-user',password:'abc  试试 &amp;'});
equal('bare password preserves symbols and literal entity inside it',customerReply('用这个：fixture-user abc&#x20;! 试试'),{...remote,username:'fixture-user',password:'abc&#x20;!'});
equal('separate spoken account and password replies',chat([{body:code},{body:'账号是 fixture-user'},{body:'密码是 004200 试试'}]),customerAccess);
equal('commentary on unheaded credentials beside a code',code+'\n用这个：fixture-user 004200，有问题再联系我',customerAccess);
equal('single-token password ends in literal note-like characters',customerReply('用这个：fixture-user 004200试试'),{...remote,username:'fixture-user',password:'004200试试'});
equal('instruction without a credential pair stays prose',customerReply('请用这个账号登录试试'),remote);
equal('two candidate pairs do not silently pick one',customerReply('fixture-user 004200 或者 other-user 778899 试试'),remote);
equal('compact copied chat transcript',chat([{body:code},{sender:'Engineer(Engineer)',body:'还需要一个管理员账号'},{body:'ugreen 123456'}]).replace(/\n/g,''),{...remote,username:'ugreen',password:'123456'});
equal('chat inline joined credentials before code',chat([{body:'帐号Fixture007，密码Fixture12345'},{sender:'Engineer(Engineer)',body:'请复制识别码'},{body:code}]),{...remote,username:'Fixture007',password:'Fixture12345'});
equal('plain Markdown continuation export',json+'\\\n用户名：fixture-user\\\n密码：FixturePass!',{...direct,username:'fixture-user',password:'FixturePass!'});
for(const [name,text] of [
 ['partial JSON','{"ip":"nas.test","port":'],
 ['out-of-range port','{"ip":"nas.test","port":65536}'],
 ['noninteger port','{"ip":"nas.test","port":"22abc"}'],
 ['host injection','{"ip":"nas.test;calc","port":22}'],
 ['only credentials with a base64-like password','账号:root\n密码:'+code],
 ['two codes',code+'\n'+Buffer.alloc(80,252).toString('base64')],
 ['two addresses',json+'\n{"ip":"other.test","port":22}'],
 ['short arbitrary text','root secret'],
 ['two conflicting usernames','账号:root\n用户名:admin\n'+json],
 ['duplicate JSON targets with conflicting credentials',JSON.stringify({ip:'nas.example.test',port:2222,username:'first-user'})+'\n'+JSON.stringify({ip:'nas.example.test',port:2222,username:'second-user'})],
 ['WeChat duplicate JSON targets with conflicting credentials',chat([{body:JSON.stringify({ip:'nas.example.test',port:2222,password:'FirstPass!'})},{body:JSON.stringify({ip:'nas.example.test',port:2222,password:'SecondPass!'})}])],
 ['WeChat credentials-only code-like password',chat([{body:'账号 fixture-user'},{body:'密码'+code}])],
 ['WeChat conflicting credentials',chat([{body:code},{body:'账号 first-user'},{body:'账号 second-user'}])],
 ['annotated credentials must not cross senders',chat([{sender:'甲',body:code},{sender:'乙',body:'用这个：fixture-user 004200，试试'}])],
 ['WeChat cross-sender credentials are ambiguous',chat([{sender:'甲',body:code},{sender:'乙',body:'账号 fixture-user\n密码FixturePass!'}])],
 ['WeChat nonbreaking credentials from another sender are ambiguous',chat([{sender:'甲',body:code},{sender:'乙',body:'ugreen\u00a0123456'}])],
 ['WeChat credentials before second target do not silently replace the first',chat([{body:code},{body:'账号 first-user\n密码FirstPass!'},{body:'账号 second-user\n密码SecondPass!'},{body:code2}])],
 ['WeChat multiple targets in one message cannot be paired',chat([{body:code+'\n'+code2},{body:'账号 fixture-user\n密码FixturePass!'}])],
]) {
 assert.equal(parse(text).kind,'incomplete',name);checks++;console.log('PASS '+name);
}
assert.equal(connectionString('nas.example.test',2222),json);
checks++;
console.log('Parser checks passed: '+checks);

