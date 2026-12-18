package local.shiyue.vault;

import android.app.AlertDialog;
import android.content.DialogInterface;
import android.widget.EditText;
import org.json.JSONArray;
import org.json.JSONObject;
import java.util.Locale;
import java.util.UUID;

final class ReadingMarks {
    private final ReaderActivity host;
    private final ReadingSync sync;
    ReadingMarks(ReaderActivity host,ReadingSync sync){this.host=host;this.sync=sync;}

    static String percent(double n){return String.format(Locale.ROOT,"%.1f%%",Math.max(0,Math.min(1,n))*100);}
    void show(){
        JSONObject state=sync.current();
        final boolean star=state.optBoolean("starred");
        String[] actions={"添加书签","写批注","书签","批注",star?"取消收藏":"收藏",sync.conflict?"处理同步冲突":"立即同步"};
        new AlertDialog.Builder(host).setTitle("阅读记录 · "+sync.status()).setItems(actions,new DialogInterface.OnClickListener(){
            public void onClick(DialogInterface d,int i){
                switch(i){
                    case 0: edit(false,null);break;
                    case 1: edit(true,null);break;
                    case 2: entries(false);break;
                    case 3: entries(true);break;
                    case 4: sync.edit("starred",!star);host.message(star?"已取消收藏":"已收藏");break;
                    default: if(sync.conflict)conflict();else {sync.sync();host.message("正在同步阅读记录");}
                }
            }
        }).show();
    }
    private void conflict(){
        new AlertDialog.Builder(host).setTitle("两端修改了同一项记录")
                .setMessage("请选择有冲突的进度、收藏或标记使用哪一端的版本。其他修改会一并同步。")
                .setPositiveButton("保留平板修改",new DialogInterface.OnClickListener(){public void onClick(DialogInterface d,int i){sync.resolve(true);}})
                .setNeutralButton("采用电脑版本",new DialogInterface.OnClickListener(){public void onClick(DialogInterface d,int i){sync.resolve(false);host.restorePositionFromState();}})
                .setNegativeButton("稍后",null).show();
    }
    private void entries(final boolean annotation){
        final String noun=annotation?"批注":"书签";
        final JSONArray array=sync.current().optJSONArray(annotation?"annotations":"bookmarks");
        if(array==null || array.length()==0){host.message("还没有"+noun);return;}
        String[] rows=new String[array.length()];
        for(int i=0;i<rows.length;i++){
            JSONObject o=array.optJSONObject(i);
            rows[i]=percent(o.optDouble("progress"))+"　"+o.optString("text");
        }
        new AlertDialog.Builder(host).setTitle(noun).setItems(rows,new DialogInterface.OnClickListener(){public void onClick(DialogInterface d,int i){
            final JSONObject o=array.optJSONObject(i);
            new AlertDialog.Builder(host).setTitle(o.optString("text"))
                    .setItems(new String[]{"跳转到标记位置","编辑"+noun,"删除"+noun},new DialogInterface.OnClickListener(){
                        public void onClick(DialogInterface dialog,int action){
                            if(action==0) host.seekMark(o.optDouble("progress"));
                            else if(action==1) edit(annotation,o);
                            else new AlertDialog.Builder(host).setTitle("删除这条"+noun+"？").setNegativeButton("取消",null)
                                    .setPositiveButton("删除",new DialogInterface.OnClickListener(){public void onClick(DialogInterface del,int ignored){
                                        sync.edit(annotation?"deleteAnnotation":"deleteBookmark",o.optString("id"));
                                    }}).show();
                        }
                    }).show();
        }}).show();
    }
    private void edit(final boolean annotation,final JSONObject existing){
        final double pos=existing==null?host.markPosition():existing.optDouble("progress");
        final EditText input=new EditText(host);
        input.setHint(annotation?"批注内容":"书签名称");
        input.setMaxLines(annotation?8:3);
        input.setText(existing==null?(annotation?"":"阅读至 "+percent(pos)):existing.optString("text"));
        input.setSelection(input.length());
        final AlertDialog dialog=new AlertDialog.Builder(host).setTitle((annotation?"批注":"书签")+" · "+percent(pos))
                .setView(input).setNegativeButton("取消",null).setPositiveButton("保存",null).create();
        dialog.setOnShowListener(new DialogInterface.OnShowListener(){ public void onShow(DialogInterface ignored){
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(new android.view.View.OnClickListener(){public void onClick(android.view.View v){
                String text=input.getText().toString().trim();
                if(text.isEmpty()){input.setError("请输入内容");return;}
                int limit=annotation?4000:160;
                if(text.codePointCount(0,text.length())>limit){input.setError("最多 "+limit+" 个字符");return;}
                String id=existing==null?UUID.randomUUID().toString():existing.optString("id");
                sync.edit(annotation?"putAnnotation":"putBookmark",ReadingSync.obj("id",id,"text",text,"progress",pos));
                dialog.dismiss();host.message("已保存"+(annotation?"批注":"书签"));
            }});
        }});
        dialog.show();
    }
}
