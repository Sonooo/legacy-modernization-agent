// Inventory Nest decorators and Next routes without importing application code.
const ts = require('typescript');
const fs = require('node:fs');
const inputs = JSON.parse(fs.readFileSync(0, 'utf8'));
const result = {controllers: [], endpoints: [], pages: [], views: [], components: [], services: [],
                modules: [], schemas: [], clients: [], diagnostics: []};
const literal = n => n && ts.isStringLiteralLike(n) ? n.text : null;
function decorators(node) {
  return (ts.getDecorators(node) || []).map(d => d.expression).filter(ts.isCallExpression);
}
function names(node) {
  return decorators(node).filter(d => d.expression.getText() === 'UseGuards')
    .flatMap(d => d.arguments.map(a => a.getText()));
}
for (const [path, code] of Object.entries(inputs)) {
  const file = ts.createSourceFile(path, code, ts.ScriptTarget.Latest, true);
  const loc = n => ({file: path, line: file.getLineAndCharacterOfPosition(n.getStart()).line + 1});
  for (const d of file.parseDiagnostics) result.diagnostics.push({file: path, code: d.code});
  const page = /^frontend\/(?:src\/)?app\/(.*)page\.[jt]sx?$/.exec(path);
  if (page) {
    const route = page[1].split('/').filter(x => x && !x.startsWith('(')).join('/');
    result.pages.push({path: '/' + route.replace(/\[(\w+)\]/g, ':$1'), file: path});
  }
  function visit(n) {
    if (ts.isClassDeclaration(n) && n.name) {
      const cls = n.name.text;
      for (const dec of decorators(n)) {
        const decorator = dec.expression.getText();
        const item = {...loc(n), symbol: cls};
        if (decorator === 'Module') result.modules.push(item);
        if (decorator === 'Injectable') result.services.push(item);
        if (decorator === 'Schema') result.schemas.push(item);
        if (decorator !== 'Controller') continue;
        result.controllers.push(item);
        const base = dec.arguments.length ? literal(dec.arguments[0]) : '';
        for (const member of n.members.filter(ts.isMethodDeclaration)) {
          for (const action of decorators(member)) {
            const method = action.expression.getText().toUpperCase();
            if (!['GET','POST','PATCH','PUT','DELETE','HEAD','OPTIONS'].includes(method)) continue;
            const route = action.arguments.length ? literal(action.arguments[0]) : '';
            if (base === null || route === null) {
              result.diagnostics.push({...loc(member), code:'dynamic-route'});
              continue;
            }
            const url = '/' + [base,route].flatMap(s => s.split('/')).filter(Boolean).join('/');
            const calls = [];
            function call(node) {
              if (ts.isCallExpression(node) && /^this\.\w+\.\w+$/.test(node.expression.getText()))
                calls.push(node.expression.getText().slice(5));
              ts.forEachChild(node, call);
            }
            if (member.body) call(member.body);
            result.endpoints.push({...loc(member), method, path:url, symbol:cls+'.'+member.name.getText(),
                                   guards:[...names(n),...names(member)], calls});
          }
        }
      }
    }
    if (path.startsWith('frontend/')) {
      if ((ts.isFunctionDeclaration(n) || ts.isVariableDeclaration(n)) && n.name &&
          /^[A-Z][a-z]/.test(n.name.getText())) result.components.push({...loc(n),symbol:n.name.getText()});
      if (ts.isCallExpression(n) && n.expression.getText() === 'setView' && literal(n.arguments[0]))
        result.views.push({...loc(n), symbol: literal(n.arguments[0])});
      if (ts.isCallExpression(n) && n.expression.getText() === 'fetch') {
        const url = n.arguments[0]?.getText() || '';
        const options = n.arguments[1];
        const method = options && ts.isObjectLiteralExpression(options) ?
          options.properties.find(p => p.name?.getText() === 'method') : null;
        if (url.includes('API_URL')) result.clients.push({...loc(n),
          path: url.slice(1,-1).replace(/^\$\{API_URL\}/, '/api').replace(/\$\{[^}]+\}/g, ':param'),
          method: method ? literal(method.initializer)?.toUpperCase() : 'GET'});
      }
    }
    ts.forEachChild(n, visit);
  }
  visit(file);
}
process.stdout.write(JSON.stringify(result));
